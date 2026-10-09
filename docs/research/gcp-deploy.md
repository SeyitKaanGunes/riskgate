# RiskGate: keyless GitLab CI to Google Cloud Run deploys, canary, monitoring and rollback

Research date: 2026-10-09. Sources are primary docs (docs.cloud.google.com, docs.gitlab.com source markdown on gitlab.com, the Terraform provider repo, the component repos and live API probes). Each section gives the page's "Last updated" date where one was visible. Anything not confirmed from a primary source is marked **UNVERIFIED**.

---

## 0. Summary of decisions

| Topic | Recommendation | Why |
|---|---|---|
| CI to GCP authentication | **Plain Workload Identity Federation (WIF) with GitLab `id_tokens`** (issuer `https://gitlab.com`). Write an `external_account` credential file, then run `gcloud auth login --cred-file`. Service account impersonation. | It is GA and fully Terraform-able, and it also works inside Duo Agent Platform flow jobs (`agent-config.yml` `id_tokens`, GitLab 19.2+). No JSON keys. |
| GitLab "Google Cloud IAM integration" (`identity: google_cloud`) | Optional. It is **Beta**, uses a different issuer (`https://auth.gcp.gitlab.com/oidc/<root-group>`) and is set up per project in the UI. | It is a GitLab-native feature, but it is Beta and not available in flow `agent-config.yml`. Don't make it the critical path. |
| `gitlab.com/google-gitlab-components/*` (cloud-run, artifact-registry, cloud-sdk, ...) | **Do not depend on them.** Every README says "**This project is archived and no longer developed or maintained.**" Last releases were 2024. | Unmaintained. They also require `identity: google_cloud`. |
| Image source | Build in GitLab CI and **push to Artifact Registry (AR)** with a WIF token. Optionally also push to the GitLab Container Registry for GitLab-native scanning and visibility. **Deploy by AR digest.** | Cloud Run accepts only AR, Docker Hub, or public GHCR directly. Anything else (including `registry.gitlab.com`) needs an AR remote repository. |
| Canary | Run `gcloud run deploy --no-traffic --tag canary`, smoke-test the tag URL, then `update-traffic --to-revisions CANARY=10`. Bake and analyse. On success run `--to-latest` and `--remove-tags canary`. On failure run `--to-revisions STABLE=100`. | All flags are documented. Rollback takes about 1 command and a few seconds. |
| Metrics | `run.googleapis.com/request_count` (label `response_code_class`) and `run.googleapis.com/request_latencies` (distribution) on resource `cloud_run_revision`, grouped by `resource.labels.revision_name`. | GA metrics, sampled every 60 s, with up to 120 s visibility delay, so bake for at least 5 minutes. |
| MCP for the monitoring agent | Google's **managed remote MCP servers**: `https://monitoring.googleapis.com/mcp` (read-only tools including `list_timeseries` and `query_range`) and `https://run.googleapis.com/mcp` (get/list/deploy, **no traffic/rollback tool**). Do the rollback with `gcloud` or the Cloud Run Admin API. | Verified by a live `tools/list` probe. See section 4.5 for the constraints on wiring these into GitLab. |
| IaC | Terraform (google provider **~> 8.0**; latest is 8.6.0 from 2026-10-06), GitLab-managed state over `backend "http" {}`, and the OpenTofu CI component `gitlab.com/components/opentofu@4.9.0` with `enable_id_tokens: true`. | GitLab's documented path. |
| Ledger DB | **Firestore (Native mode, `(default)` database)**, one collection per environment. | Persists across revisions and instances and is free-tier eligible. The Cloud Run filesystem is in-memory, and GCS FUSE has no file locking. |
| Region | `us-central1` | Tier-1 pricing, so the Cloud Run free tier applies as a spend discount. |

---

## 1. Workload Identity Federation for GitLab.com (zero long-lived keys)

### 1.1 Verified facts

- **Issuer:** `https://gitlab.com`. Google's GitLab SaaS instructions say `Issuer URL: https://gitlab.com`, and `https://gitlab.com/.well-known/openid-configuration` returns `"issuer": "https://gitlab.com"` (checked live 2026-10-09). GitLab's own tutorial says to add a trailing slash. Use **no** trailing slash, matching Google and the `iss` claim.
- **Audience:** Google's GitLab SaaS steps use "Audiences: Default audience". With `allowed_audiences` empty, the token `aud` must equal the provider's full resource name, with or without the `https:` prefix:
  `https://iam.googleapis.com/projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/<POOL_ID>/providers/<PROVIDER_ID>` (Terraform provider docs, `oidc.allowed_audiences`). This is the narrowest possible audience, which is also what GitLab's flow docs recommend.
- **An attribute condition is mandatory in practice for GitLab SaaS.** Google's warning: GitLab SaaS uses a single issuer URL across all organizations, so "you must use an attribute condition that restricts access to tokens issued by your ... GitLab group". The documented form is `assertion.namespace_id=='GROUP_ID'`, optionally `&& assertion.environment=='production'`. Google also says: "You must have an attribute mapping for all attribute condition fields."
- Use **numeric IDs, not paths** (`namespace_id`, `project_id`). Path-based conditions such as `namespace_path.startsWith(...)`, used in GitLab's guided-explorations sample, are open to squatting. Google says the same about GitHub name fields.
- The pool ID prefix `gcp-` is reserved. Use the **project number** (not the ID) in `principal://` and `principalSet://` members.
- Relevant GitLab ID-token claims are all strings (from `doc/ci/secrets/id_token_authentication.md`):
  - `sub`: defaults to `project_path:{group}/{project}:ref_type:{type}:ref:{branch_name}`.
  - `project_id`, `namespace_id`, `ref`, `ref_type`, `ref_path`, `ref_protected` (`"true"`/`"false"`), `environment`, `environment_protected`, `deployment_tier` (only when the job has `environment:`), `pipeline_source`, `job_id`, `sha`, `runner_environment`, `project_visibility`.
  - `job_source` ("Always", GitLab 18.9+). One documented value is **`duo_workflow`**, meaning "Job initiated by GitLab Duo Agent Platform".
  - In MR pipelines, `project_id` is the **source** project. Fork MR pipelines therefore carry the fork's ID, and a `project_id` condition blocks them. That matters for a **public** repo.

### 1.2 Bootstrap with gcloud (one time, as a human Owner)

From Google's GitLab SaaS steps (page last updated 2026-10-08):

```bash
PROJECT_ID=riskgate-demo
PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')
GITLAB_GROUP_ID=12345678        # numeric group ID, shown on the group's home page
GITLAB_PROJECT_ID=87654321      # numeric project ID

gcloud services enable iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com \
  run.googleapis.com artifactregistry.googleapis.com monitoring.googleapis.com firestore.googleapis.com \
  --project=$PROJECT_ID

gcloud iam workload-identity-pools create gitlab-riskgate \
  --project=$PROJECT_ID --location="global" \
  --display-name="GitLab.com RiskGate" --description="GitLab CI + Duo flows for riskgate"

gcloud iam workload-identity-pools providers create-oidc gitlab-com \
  --project=$PROJECT_ID --location="global" \
  --workload-identity-pool="gitlab-riskgate" \
  --issuer-uri="https://gitlab.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.project_id=assertion.project_id,attribute.namespace_id=assertion.namespace_id,attribute.ref_protected=assertion.ref_protected,attribute.job_source=assertion.job_source" \
  --attribute-condition="assertion.namespace_id=='${GITLAB_GROUP_ID}' && assertion.project_id=='${GITLAB_PROJECT_ID}'"

# Allow only protected-ref CI jobs (main, protected tags) of this project to impersonate the deployer SA
gcloud iam service-accounts add-iam-policy-binding riskgate-deployer@${PROJECT_ID}.iam.gserviceaccount.com \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/gitlab-riskgate/attribute.ref_protected/true"
```

Because the provider's condition already pins the token to our project, a pool-wide `principalSet ... /attribute.<x>/<value>` is effectively project-scoped. That is why the pool should be dedicated to this one project.

Optional stricter mapping (recommended): use CEL to separate "agent jobs" from "protected CI jobs" in a single attribute. Google supports CEL in mappings ("build complex attributes using CEL"). The exact expression is **UNVERIFIED**, so test it once.

```
attribute.ci_trust = assertion.job_source == "duo_workflow" ? "agent" : (assertion.ref_protected == "true" ? "protected" : "unprotected")
```

Then bind the deployer SA to `.../attribute.ci_trust/protected` and the agent SA to `.../attribute.ci_trust/agent`.

### 1.3 CI job: credential config file and gcloud (Google's documented GitLab SaaS snippet, adapted)

Google's example writes the JWT to a file plus an `external_account` JSON, and sets `GOOGLE_APPLICATION_CREDENTIALS`. Client libraries, Terraform's google provider, and `gcloud auth login --cred-file` all consume that file.

```yaml
# .gitlab/ci/gcp-auth.yml  (include from .gitlab-ci.yml)
variables:
  GCP_PROJECT_ID: "riskgate-demo"
  GCP_PROJECT_NUMBER: "123456789012"
  GCP_REGION: "us-central1"
  WIF_POOL: "gitlab-riskgate"
  WIF_PROVIDER: "gitlab-com"
  DEPLOYER_SA: "riskgate-deployer@riskgate-demo.iam.gserviceaccount.com"
  AR_HOST: "us-central1-docker.pkg.dev"
  AR_IMAGE: "us-central1-docker.pkg.dev/riskgate-demo/riskgate/autonomy-ledger"

.gcp-oidc:
  id_tokens:
    GCP_ID_TOKEN:
      aud: https://iam.googleapis.com/projects/${GCP_PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/providers/${WIF_PROVIDER}
  variables:
    GOOGLE_APPLICATION_CREDENTIALS: ${CI_BUILDS_DIR}/.gcp_wif.json   # outside the repo checkout
    GOOGLE_CLOUD_PROJECT: ${GCP_PROJECT_ID}
    CLOUDSDK_CORE_PROJECT: ${GCP_PROJECT_ID}

.gcp-credfile:
  extends: .gcp-oidc
  before_script:
    - echo "$GCP_ID_TOKEN" > "${CI_BUILDS_DIR}/.gcp_id_token.jwt"
    - |
      cat > "$GOOGLE_APPLICATION_CREDENTIALS" <<EOF
      {
        "type": "external_account",
        "audience": "//iam.googleapis.com/projects/${GCP_PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/providers/${WIF_PROVIDER}",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "token_url": "https://sts.googleapis.com/v1/token",
        "credential_source": { "file": "${CI_BUILDS_DIR}/.gcp_id_token.jwt" },
        "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${DEPLOYER_SA}:generateAccessToken"
      }
      EOF

.gcloud:
  extends: .gcp-credfile
  image: gcr.io/google.com/cloudsdktool/google-cloud-cli:587.0.0-slim   # 588.0.0 is latest (2026-10-02)
  before_script:
    - !reference [.gcp-credfile, before_script]
    - gcloud auth login --cred-file="$GOOGLE_APPLICATION_CREDENTIALS" --quiet
    - gcloud config set project "$GCP_PROJECT_ID"
```

- `id_tokens.aud` accepts CI/CD variables (`doc/ci/yaml/_index.md`).
- `gcloud auth login --cred-file=CRED_FILE` accepts "external account configuration file (workload identity pool, generated by ... `gcloud iam workload-identity-pools create-cred-config`)" (gcloud reference).
- Equivalent generator command, instead of the hand-written JSON (gcloud reference for `create-cred-config`):

  ```bash
  gcloud iam workload-identity-pools create-cred-config \
    projects/$GCP_PROJECT_NUMBER/locations/global/workloadIdentityPools/$WIF_POOL/providers/$WIF_PROVIDER \
    --service-account="$DEPLOYER_SA" \
    --credential-source-file="${CI_BUILDS_DIR}/.gcp_id_token.jwt" \
    --output-file="$GOOGLE_APPLICATION_CREDENTIALS"
  ```

- `token_url`: Google's snippet now shows a regional `https://sts.REGION.rep.googleapis.com/v1/token` and says "If regional endpoints aren't available, you can use https://sts.googleapis.com/v1/token". The global endpoint is the safe choice.
- The SA access token defaults to 1 hour (`--service-account-token-lifetime-seconds`). Keep bake/analysis jobs under 1 hour. How long the GitLab ID token itself lives is **UNVERIFIED**; GitLab's docs give no fixed number.

#### curl-only variant (for `docker:*-cli` jobs that lack gcloud)

These are GitLab's documented STS and `generateAccessToken` calls (`doc/ci/cloud_services/google_cloud/_index.md`):

```bash
apk add --no-cache curl jq
AUD="//iam.googleapis.com/projects/${GCP_PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/providers/${WIF_PROVIDER}"
PAYLOAD=$(jq -n --arg aud "$AUD" --arg tok "$GCP_ID_TOKEN" '{audience:$aud,
  grantType:"urn:ietf:params:oauth:grant-type:token-exchange",
  requestedTokenType:"urn:ietf:params:oauth:token-type:access_token",
  scope:"https://www.googleapis.com/auth/cloud-platform",
  subjectTokenType:"urn:ietf:params:oauth:token-type:jwt", subjectToken:$tok}')
FEDERATED_TOKEN=$(curl -sS --fail-with-body https://sts.googleapis.com/v1/token \
  -H 'Content-Type: application/json' -d "$PAYLOAD" | jq -r .access_token)
GCP_ACCESS_TOKEN=$(curl -sS --fail-with-body \
  "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${DEPLOYER_SA}:generateAccessToken" \
  -H "Authorization: Bearer ${FEDERATED_TOKEN}" -H 'Content-Type: application/json' \
  -d '{"scope":["https://www.googleapis.com/auth/cloud-platform"]}' | jq -r .accessToken)
# gcloud can also use it directly: export CLOUDSDK_AUTH_ACCESS_TOKEN="$GCP_ACCESS_TOKEN"
```

There is **no official GitLab equivalent of `google-github-actions/auth`**. The options are this snippet, `identity: google_cloud` (1.4), or the archived components (1.5).

### 1.4 GitLab's native "Google Cloud IAM integration" (`identity: google_cloud`)

From `doc/integration/google_cloud_iam.md` and `doc/ci/yaml/_index.md#identity`:

- It is GitLab.com only, and `identity` is a **Beta** job keyword. It was enabled on GitLab.com in 17.1.
- Setup is under **Settings > Integrations > Google Cloud IAM**, either as a **Guided setup** or **Manual setup**. Manual setup takes the GCP project ID, project number, pool ID and provider ID.
- The **issuer is different**: `https://auth.gcp.gitlab.com/oidc/<top-level-group>`, which "must exactly match the value" shown on the integration page.
- Recommended mapping: `attribute.guest_access`, `reporter_access`, `developer_access`, `maintainer_access`, `owner_access`, `namespace_id`, `namespace_path`, `project_id`, `project_path`, `user_id`, `user_login`, `user_email`, `user_access_level`, and `google.subject=assertion.sub`. Restrict with `assertion.project_id` or `assertion.namespace_id`.
- In a job, `identity: google_cloud` populates `GOOGLE_APPLICATION_CREDENTIALS` and `CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE`, which gcloud and crane pick up automatically.
- It uses **direct resource access** rather than SA impersonation, for example:

  ```bash
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/$POOL_ID/attribute.developer_access/true" \
    --role="roles/artifactregistry.writer"
  ```

- The companion integration **Google Artifact Management** (`doc/user/project/integrations/google_artifact_management.md`) adds the variables `GOOGLE_ARTIFACT_REGISTRY_PROJECT_ID`, `GOOGLE_ARTIFACT_REGISTRY_REPOSITORY_NAME` and `GOOGLE_ARTIFACT_REGISTRY_REPOSITORY_LOCATION`, plus a **Deploy > Google Artifact Registry** UI. It supports Docker-format **Standard** repositories only.
- Verdict: it is nice for the "uses GitLab platform features" story and can be enabled alongside plain WIF (a separate pool and provider). Plain WIF is better as the main path because `identity:` is not a supported key in flow `agent-config.yml`, which only allows `image`, `setup_script`, `network_policy`, `cache` and `id_tokens`.

### 1.5 Official GitLab CI components for Google Cloud (status: archived)

Checked via the `gitlab.com/api/v4/groups/google-gitlab-components/projects` API and each README on 2026-10-09:

| Component path | Inputs | Latest release | Status |
|---|---|---|---|
| `gitlab.com/google-gitlab-components/cloud-run/deploy-cloud-run@0.2.0` | `project_id`*, `region`*, `service`*, `image`, `source`, `stage`=`deploy`, `as`=`deploy-cloud-run` | 0.2.0 (2024-07-18) | README: "archived and no longer developed or maintained" |
| `gitlab.com/google-gitlab-components/artifact-registry/upload-artifact-registry@0.1.1` | `source`* (GitLab registry image), `target`* (`<loc>-docker.pkg.dev/<proj>/<repo>/<img:tag>`), `as`, `stage` | 0.1.1 (2024-05-22) | archived |
| `gitlab.com/google-gitlab-components/cloud-sdk/run-gcloud` | `project_id`*, `commands`*, `as`, `stage`=`build` | (no releases) | archived |
| `.../gke`, `.../gae`, `.../cloud-storage`, `.../cloud-deploy` | | | archived |

All of them set `identity: google_cloud` and use `us-docker.pkg.dev/gcb-catalog-release/preview/...@sha256:` images. The `deploy-cloud-run` component **does not support custom runtime service accounts** (README). Recommendation: don't use them. Write the 10 lines of `gcloud` yourself (section 3).

### 1.6 Using the same WIF from Duo Agent Platform flows (the monitoring agent)

From `doc/user/duo_agent_platform/flows/execution/_index.md` (commit 2026-10-08) and `execution-variables.md`:

- Since **GitLab 19.2**, `.gitlab/duo/agent-config.yml` (read **only from the default branch**) supports `id_tokens`. Each token becomes an environment variable in the flow job.
- The flow sandbox (SRT) blocks the network by default. Allow the Google endpoints. Wildcards like `*.googleapis.com` are allowed, but a bare `"*"` is not.

```yaml
# .gitlab/duo/agent-config.yml
image: python:3.13-slim
id_tokens:
  GCP_ID_TOKEN:
    aud: https://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/gitlab-riskgate/providers/gitlab-com
setup_script:
  - pip install --quiet google-cloud-monitoring==2.31.0 google-cloud-run==0.16.2 google-auth==2.58.0
  - echo "$GCP_ID_TOKEN" > /tmp/gcp_id_token.jwt
  - |
    cat > /tmp/gcp_wif.json <<'EOF'
    {"type":"external_account",
     "audience":"//iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/gitlab-riskgate/providers/gitlab-com",
     "subject_token_type":"urn:ietf:params:oauth:token-type:jwt",
     "token_url":"https://sts.googleapis.com/v1/token",
     "credential_source":{"file":"/tmp/gcp_id_token.jwt"},
     "service_account_impersonation_url":"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/riskgate-agent@riskgate-demo.iam.gserviceaccount.com:generateAccessToken"}
    EOF
network_policy:
  include_recommended_allowed: true
  allowed_domains:
    - sts.googleapis.com
    - iamcredentials.googleapis.com
    - monitoring.googleapis.com
    - run.googleapis.com
    - "*.run.app"
```

Known limits of flow jobs:

- **Custom CI/CD variables are not available.** Hard-code the non-secret IDs, as above.
- `CI_COMMIT_SHA` and `CI_REGISTRY_IMAGE` are filtered out.
- The job runs as the flow service account using composite identity.

Whether `GOOGLE_APPLICATION_CREDENTIALS` exported in `setup_script` survives into the agent's tool shell is **UNVERIFIED**. Pass the path explicitly to your scripts, for example `--creds /tmp/gcp_wif.json`.

---

## 2. Image source: GitLab Container Registry vs Artifact Registry

Verified from Cloud Run "Deploy container images" (last updated 2026-10-07):

> "You can directly use container images stored in Artifact Registry, or public images from Docker Hub or GitHub Container Registry. Google recommends the use of Artifact Registry." To use container images from other registries, set up an Artifact Registry remote repository. Alternatively, you can temporarily pull and push images to Artifact Registry with `docker push`.

So **Cloud Run cannot pull `registry.gitlab.com/...` directly.** The page also says:

- "The container image is imported by Cloud Run when deployed. Cloud Run keeps this copy of the container image as long as it is used by a serving revision."
- A deploy by tag "will be resolved to a digest and the revision will always serve this particular digest."

**Recommended (simplest, keyless, deterministic):**

1. Build once in GitLab CI (`docker:29-cli` with the `docker:29-dind` service). GitLab.com `saas-linux-*` hosted runners run privileged and support dind.
2. Push to the GitLab Container Registry with `CI_REGISTRY_USER`/`CI_REGISTRY_PASSWORD`, which are per-job tokens rather than long-lived keys. This feeds GitLab Container Scanning, SBOM and the registry UI.
3. Push the same image to **AR** using the WIF access token: `docker login -u oauth2accesstoken --password-stdin https://us-central1-docker.pkg.dev`. This method is documented by AR and was last updated 2026-10-08.
4. Record the **AR digest** and deploy `AR_IMAGE@sha256:...`. Run cosign keyless signing (`id_tokens: SIGSTORE_ID_TOKEN: aud: sigstore`) on that digest.

```yaml
build-image:
  stage: package
  extends: .gcp-oidc
  image: docker:29-cli
  services: [docker:29-dind]
  variables:
    DOCKER_TLS_CERTDIR: "/certs"
  rules:
    - if: $CI_COMMIT_REF_PROTECTED == "true"     # the deployer SA only trusts protected refs
  script:
    - apk add --no-cache curl jq
    - echo "$CI_REGISTRY_PASSWORD" | docker login -u "$CI_REGISTRY_USER" --password-stdin "$CI_REGISTRY"
    - docker build --pull --build-arg GIT_SHA="$CI_COMMIT_SHA" -t "$CI_REGISTRY_IMAGE:$CI_COMMIT_SHA" -t "$AR_IMAGE:$CI_COMMIT_SHA" .
    - docker push "$CI_REGISTRY_IMAGE:$CI_COMMIT_SHA"
    # --- WIF -> Google access token (curl variant from 1.3) ---
    - |
      AUD="//iam.googleapis.com/projects/${GCP_PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL}/providers/${WIF_PROVIDER}"
      PAYLOAD=$(jq -n --arg aud "$AUD" --arg tok "$GCP_ID_TOKEN" '{audience:$aud,grantType:"urn:ietf:params:oauth:grant-type:token-exchange",requestedTokenType:"urn:ietf:params:oauth:token-type:access_token",scope:"https://www.googleapis.com/auth/cloud-platform",subjectTokenType:"urn:ietf:params:oauth:token-type:jwt",subjectToken:$tok}')
      FED=$(curl -sS --fail-with-body https://sts.googleapis.com/v1/token -H 'Content-Type: application/json' -d "$PAYLOAD" | jq -r .access_token)
      GTOK=$(curl -sS --fail-with-body "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${DEPLOYER_SA}:generateAccessToken" -H "Authorization: Bearer $FED" -H 'Content-Type: application/json' -d '{"scope":["https://www.googleapis.com/auth/cloud-platform"]}' | jq -r .accessToken)
      echo "$GTOK" | docker login -u oauth2accesstoken --password-stdin "https://${AR_HOST}"
    - docker push "$AR_IMAGE:$CI_COMMIT_SHA"
    - echo "IMAGE_REF=$(docker inspect --format='{{range .RepoDigests}}{{println .}}{{end}}' "$AR_IMAGE:$CI_COMMIT_SHA" | grep "^${AR_IMAGE}@")" >> build.env
    - cat build.env
  artifacts:
    reports:
      dotenv: build.env
```

**Alternatives:**

- **AR remote repository** with a custom upstream `https://registry.gitlab.com`. Custom Docker upstream URLs are supported (HTTPS only). For a private GitLab project it needs `--remote-username` plus `--remote-password-secret-version`, which means a long-lived GitLab deploy token in Secret Manager. That defeats "zero long-lived keys". Whether it works anonymously for a public GitLab project is **UNVERIFIED**. The pull path would look like `us-central1-docker.pkg.dev/PROJECT/gitlab-remote/<group>/<project>/<image>:<tag>`.

  ```bash
  gcloud artifacts repositories create gitlab-remote --project=$PROJECT_ID --repository-format=docker \
    --location=us-central1 --mode=remote-repository --remote-repo-config-desc="GitLab registry" \
    --remote-docker-repo=https://registry.gitlab.com
  ```

  Terraform equivalent: `mode = "REMOTE_REPOSITORY"` with `remote_repository_config { docker_repository { custom_repository { uri = "https://registry.gitlab.com" } } }`. Add `upstream_credentials { username_password_credentials {...} }` if the project is private. Remote repositories have their own limit: no layers larger than 9.9 GB.
- **`crane copy`** from the GitLab registry to AR preserves the digest exactly. The archived `upload-artifact-registry` component did this.

---

## 3. Cloud Run canary, promote, rollback (exact commands)

Verified from "Rollbacks, gradual rollouts, and traffic migration" (last updated 2026-10-07), `gcloud run deploy` (2026-09-29) and `gcloud run services update-traffic` (2026-05-27).

**Key flag semantics (quoted or paraphrased from the gcloud reference):**

- `--no-traffic`: "assigns any traffic assigned to the LATEST revision to the specific revision bound to LATEST before the deployment ... After a deployment with this flag the LATEST revision will not receive traffic on future deployments. To restore ... run `gcloud run services update-traffic` with `--to-latest`."
- `--tag=TAG`: "Traffic tag to assign to the newly created revision." The tag URL is `https://TAG---SERVICE-PROJECT_NUMBER.REGION.run.app` (deterministic form) or `https://green---myservice-abcdef.a.run.app`.
- `--to-revisions=REV=PCT`: "If under 100 percent of traffic is assigned ... traffic is scaled up or down proportionally" for the other serving revisions. `LATEST` is accepted as a revision name.
- `--to-tags=TAG=PCT`, `--update-tags`, `--remove-tags`, `--set-tags`, `--clear-tags`. When combined with traffic flags, tags change first.
- `--[no-]deploy-health-check` is on by default. One instance must pass its startup probe or the deploy fails, which acts as a free pre-canary gate.
- `--revision-suffix=X` gives a revision named `SERVICE-X`. Keep it short and unique.

### 3.1 Pipeline jobs (prod; staging is just `gcloud run deploy ledger-staging --image "$IMAGE_REF"`)

```yaml
variables:
  PROD_SVC: ledger-prod

deploy-canary:
  stage: release
  extends: .gcloud
  needs: [build-image]
  environment: { name: production, deployment_tier: production }   # protected env -> human approval for "supervised"
  script:
    - apt-get update -qq && apt-get install -y -qq jq >/dev/null
    - STABLE=$(gcloud run services describe "$PROD_SVC" --region "$GCP_REGION" --format=json | jq -r '[.status.traffic[] | select(.percent==100)][0].revisionName')
    - gcloud run deploy "$PROD_SVC" --image "$IMAGE_REF" --region "$GCP_REGION" --no-traffic --tag canary --revision-suffix "p${CI_PIPELINE_IID}" --quiet
    - CANARY=$(gcloud run services describe "$PROD_SVC" --region "$GCP_REGION" --format='value(status.latestCreatedRevisionName)')
    - CANARY_URL=$(gcloud run services describe "$PROD_SVC" --region "$GCP_REGION" --format=json | jq -r '.status.traffic[] | select(.tag=="canary") | .url')
    - curl -fsS "$CANARY_URL/health" && curl -fsS "$CANARY_URL/version"
    - gcloud run services update-traffic "$PROD_SVC" --region "$GCP_REGION" --to-revisions "${CANARY}=10" --quiet
    - printf 'STABLE_REVISION=%s\nCANARY_REVISION=%s\nCANARY_URL=%s\n' "$STABLE" "$CANARY" "$CANARY_URL" > canary.env
  artifacts: { reports: { dotenv: canary.env } }

canary-analysis:            # deterministic gate; the Duo monitoring agent can read the same numbers
  stage: monitor
  extends: .gcp-credfile
  image: python:3.13-slim
  needs: [deploy-canary]
  script:
    - pip install --quiet google-cloud-monitoring==2.31.0
    - python scripts/load.py --url "$PROD_URL" --seconds 240 &        # synthetic traffic, see 4.4
    - sleep 360                                                       # metrics lag up to ~3 min
    - python scripts/canary_check.py --project "$GCP_PROJECT_ID" --service "$PROD_SVC"
        --canary "$CANARY_REVISION" --stable "$STABLE_REVISION" --minutes 8

promote:
  stage: release
  extends: .gcloud
  needs: [deploy-canary, canary-analysis]
  script:
    - gcloud run services update-traffic "$PROD_SVC" --region "$GCP_REGION" --to-latest --quiet
    - gcloud run services update-traffic "$PROD_SVC" --region "$GCP_REGION" --remove-tags canary --quiet

rollback:
  stage: release
  extends: .gcloud
  needs: [deploy-canary, canary-analysis]
  when: on_failure          # runs automatically when canary-analysis fails
  script:
    - gcloud run services update-traffic "$PROD_SVC" --region "$GCP_REGION" --to-revisions "${STABLE_REVISION}=100" --quiet
    - gcloud run services update-traffic "$PROD_SVC" --region "$GCP_REGION" --remove-tags canary --quiet
```

**Manual or agent rollback at any time** (documented in the gcloud reference):

```bash
gcloud run revisions list --service ledger-prod --region us-central1 --format='table(metadata.name,status.conditions[0].status,metadata.creationTimestamp)'
gcloud run services update-traffic ledger-prod --region us-central1 --to-revisions ledger-prod-p41=100
```

### 3.2 Rollback from Python (Cloud Run Admin API v2, for the monitoring agent)

The proto `google/cloud/run/v2/service.proto` `UpdateServiceRequest` has `service` (required), `update_mask` (optional), `validate_only` and `allow_missing`. The Python field naming (`type_`) follows proto-plus convention and is **UNVERIFIED** at runtime. Test once.

```python
from google.cloud import run_v2
from google.protobuf import field_mask_pb2

def rollback(project: str, region: str, service: str, stable_revision: str) -> None:
    client = run_v2.ServicesClient()
    name = f"projects/{project}/locations/{region}/services/{service}"
    svc = client.get_service(name=name)
    svc.traffic = [run_v2.TrafficTarget(
        type_=run_v2.TrafficTargetAllocationType.TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION,
        revision=stable_revision, percent=100)]
    op = client.update_service(request=run_v2.UpdateServiceRequest(
        service=svc, update_mask=field_mask_pb2.FieldMask(paths=["traffic"])))
    op.result(timeout=300)
```

### 3.3 Gotchas

- **Terraform vs CI drift.** Terraform owns the service shell, and CI changes image and traffic. Add `lifecycle { ignore_changes = [client, client_version, template[0].containers[0].image, template[0].revision, template[0].labels, template[0].annotations, traffic] }`. This is a common practice, not quoted from Google. If you manage traffic in Terraform instead, Google's Terraform samples set `traffic { type = "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION" revision = "green" percent = 100 }`, and the revision must already exist.
- Create the service with Terraform first, using the placeholder `us-docker.pkg.dev/cloudrun/container/hello`, so CI always updates an existing service. Using `--no-traffic` on a brand-new service is reported to fail (**UNVERIFIED**).
- `--allow-unauthenticated` needs `run.services.setIamPolicy` (`roles/run.admin`). Keep the `allUsers` invoker grant in Terraform so the CI deployer only needs `roles/run.developer`.
- Rolling back to a revision whose image was deleted by an AR cleanup policy may fail. Cloud Run keeps the image only "as long as it is used by a serving revision". Keep the last 10 versions.
- Reserved paths: you can't use paths starting with `/_ah/`, and "some paths ending with `z`". Google recommends avoiding all paths ending in `z`, so use **`/health`, not `/healthz`** (Cloud Run Known issues).
- Flows **cannot** be triggered by service accounts or alerts; triggers must come from a human action. So the automatic rollback must live in the **CI pipeline** (`canary-analysis` then `rollback`) or inside an already-running flow. A Cloud Monitoring alert cannot kick off the Duo flow.
- **Supervised tier = GitLab protected environment `production` with deployment approvals.** Approvals are a Premium/Ultimate feature; which tier the hackathon group has is **UNVERIFIED**. The ID token then carries `environment=production` and `environment_protected=true`, which you can also use in WIF bindings.

---

## 4. Cloud Monitoring: reading Cloud Run health per revision

### 4.1 Metric facts (GCP metrics list, last updated 2026-10-08; monitored-resource list)

| Metric | Kind/type/unit | Resources | Labels |
|---|---|---|---|
| `run.googleapis.com/request_count` | `DELTA`, `INT64`, `1` | `cloud_run_revision`, `cloud_run_instance` | `response_code`, `response_code_class`, `route` (always empty) |
| `run.googleapis.com/request_latencies` | `DELTA`, `DISTRIBUTION`, `ms` | same | `response_code`, `response_code_class`, `route` |
| `run.googleapis.com/request_latency/e2e_latencies` | BETA, `DELTA`, `DISTRIBUTION`, `ms` | same | `response_code`, `response_code_class` |
| `run.googleapis.com/container/instance_count` | `GAUGE`, `INT64` | revision, instance, worker_pool | `state` (`active`/`idle`) |

- `cloud_run_revision` resource labels: `project_id`, `service_name`, `revision_name`, `location`, `configuration_name`.
- `request_count` excludes requests that never reached a container (unauthorized, or max instances reached).
- All of these are "Sampled every 60 seconds. After sampling, data is not visible for up to 120 seconds."
- These metrics now map to two resource types, so **always filter `resource.type = "cloud_run_revision"`**. In PromQL, add `monitored_resource="cloud_run_revision"`, otherwise you get "metric is configured to be used with more than one monitored resource type".

### 4.2 `timeSeries.list` filter syntax

```
metric.type = "run.googleapis.com/request_count"
AND resource.type = "cloud_run_revision"
AND resource.labels.service_name = "ledger-prod"
AND resource.labels.location = "us-central1"
```

Aggregation for a single window total per revision and class:

- `alignmentPeriod = <window>s`
- `perSeriesAligner = ALIGN_DELTA` (valid for DELTA; keeps the value type)
- `crossSeriesReducer = REDUCE_SUM` (valid for numeric and distribution DELTA)
- `groupByFields = ["resource.labels.revision_name","metric.labels.response_code_class"]`

For latency: `ALIGN_DELTA` + `REDUCE_PERCENTILE_95` gives a DOUBLE in ms. `REDUCE_PERCENTILE_95` is valid for "GAUGE and DELTA metrics of numeric and distribution type" (`google/monitoring/v3/common.proto`).

### 4.3 Python (`google-cloud-monitoring`, latest 2.32.0 from 2026-10-01; official sample pins 2.23.1)

This follows the official `monitoring_read_timeseries_*` samples (`GoogleCloudPlatform/python-docs-samples/monitoring/snippets/v3/cloud-client/snippets.py`), adapted for Cloud Run.

```python
# scripts/canary_check.py
from __future__ import annotations
import argparse, sys, time
from dataclasses import dataclass
from google.cloud import monitoring_v3

FULL = monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL
Aligner = monitoring_v3.Aggregation.Aligner
Reducer = monitoring_v3.Aggregation.Reducer

@dataclass
class RevStats:
    revision: str
    total: int = 0
    e5xx: int = 0
    e4xx: int = 0
    p95_ms: float | None = None
    @property
    def error_rate(self) -> float:
        return self.e5xx / self.total if self.total else 0.0

def _interval(minutes: int) -> monitoring_v3.TimeInterval:
    now = time.time(); s = int(now); n = int((now - s) * 10**9)
    return monitoring_v3.TimeInterval({"end_time": {"seconds": s, "nanos": n},
                                       "start_time": {"seconds": s - minutes * 60, "nanos": n}})

def revision_stats(project: str, service: str, minutes: int = 10, region: str | None = None) -> dict[str, RevStats]:
    client = monitoring_v3.MetricServiceClient()   # ADC: GOOGLE_APPLICATION_CREDENTIALS (WIF file) or Cloud Run SA
    name = f"projects/{project}"
    base = f'resource.type = "cloud_run_revision" AND resource.labels.service_name = "{service}"'
    if region:
        base += f' AND resource.labels.location = "{region}"'
    window = {"seconds": minutes * 60}
    out: dict[str, RevStats] = {}

    counts = client.list_time_series(request={
        "name": name,
        "filter": f'metric.type = "run.googleapis.com/request_count" AND {base}',
        "interval": _interval(minutes), "view": FULL,
        "aggregation": monitoring_v3.Aggregation({
            "alignment_period": window,
            "per_series_aligner": Aligner.ALIGN_DELTA,
            "cross_series_reducer": Reducer.REDUCE_SUM,
            "group_by_fields": ["resource.labels.revision_name", "metric.labels.response_code_class"],
        }),
    })
    for ts in counts:
        rev = ts.resource.labels["revision_name"]
        cls = ts.metric.labels.get("response_code_class", "")
        n = sum(p.value.int64_value for p in ts.points)
        st = out.setdefault(rev, RevStats(rev))
        st.total += n
        if cls == "5xx": st.e5xx += n
        elif cls == "4xx": st.e4xx += n

    lat = client.list_time_series(request={
        "name": name,
        "filter": f'metric.type = "run.googleapis.com/request_latencies" AND {base}',
        "interval": _interval(minutes), "view": FULL,
        "aggregation": monitoring_v3.Aggregation({
            "alignment_period": window,
            "per_series_aligner": Aligner.ALIGN_DELTA,
            "cross_series_reducer": Reducer.REDUCE_PERCENTILE_95,
            "group_by_fields": ["resource.labels.revision_name"],
        }),
    })
    for ts in lat:
        vals = [p.value.double_value for p in ts.points]
        if vals:
            out.setdefault(ts.resource.labels["revision_name"], RevStats(ts.resource.labels["revision_name"])).p95_ms = max(vals)
    return out

def verdict(stats, canary, stable, *, min_requests=30, max_err=0.02, max_err_delta=0.01, max_p95_ratio=1.5):
    c, s = stats.get(canary), stats.get(stable)
    if not c or c.total < min_requests:
        return "INCONCLUSIVE", f"canary has {c.total if c else 0} requests (< {min_requests})"
    if c.error_rate > max_err and c.error_rate - (s.error_rate if s else 0) > max_err_delta:
        return "FAIL", f"canary 5xx rate {c.error_rate:.2%} vs stable {s.error_rate if s else 0:.2%}"
    if s and s.p95_ms and c.p95_ms and c.p95_ms > max_p95_ratio * s.p95_ms:
        return "FAIL", f"canary p95 {c.p95_ms:.0f}ms vs stable {s.p95_ms:.0f}ms"
    return "PASS", f"canary {c.total} req, 5xx {c.error_rate:.2%}, p95 {c.p95_ms}"

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for a in ("--project", "--service", "--canary", "--stable"): ap.add_argument(a, required=True)
    ap.add_argument("--minutes", type=int, default=10)
    a = ap.parse_args()
    st = revision_stats(a.project, a.service, a.minutes)
    v, why = verdict(st, a.canary, a.stable)
    print(v, why, {k: vars(x) for k, x in st.items()})
    sys.exit(0 if v == "PASS" else 1)     # INCONCLUSIVE -> fail closed (rollback); change if desired
```

IAM: the reader needs `roles/monitoring.viewer`. Free tier for Monitoring API reads covers the first 1 million time series returned per billing account.

### 4.4 PromQL alternative (Prometheus HTTP API, last updated 2026-10-08)

- Endpoint: `https://monitoring.googleapis.com/v1/projects/PROJECT_ID/location/global/prometheus/api/v1/query` (also `/query_range`), using OAuth bearer auth.
- Google: "The Prometheus HTTP endpoints aren't available in the Cloud Monitoring language-specific client libraries", so use `google-auth` with `AuthorizedSession`.
- Metric naming: either UTF-8 quoting (`{"run.googleapis.com/request_count", ...}`) or legacy `run_googleapis_com:request_count`. Distributions expose `_bucket`, `_sum` and `_count`.
- Monarch differences: `rate()` on a GAUGE fails, `histogram_quantile` with no samples drops the point, and parity is with Prometheus 2.44.

```python
import google.auth
from google.auth.transport.requests import AuthorizedSession

creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/monitoring.read"])
s = AuthorizedSession(creds)
URL = "https://monitoring.googleapis.com/v1/projects/riskgate-demo/location/global/prometheus/api/v1/query"
SEL = 'monitored_resource="cloud_run_revision",service_name="ledger-prod"'
err_ratio = (f'sum by (revision_name) (rate({{"run.googleapis.com/request_count",{SEL},response_code_class="5xx"}}[5m]))'
             f' / sum by (revision_name) (rate({{"run.googleapis.com/request_count",{SEL}}}[5m]))')
p95 = (f'histogram_quantile(0.95, sum by (le, revision_name) '
       f'(rate({{"run.googleapis.com/request_latencies_bucket",{SEL}}}[5m])))')
for q in (err_ratio, p95):
    r = s.post(URL, data={"query": q}); r.raise_for_status()
    print(r.json()["data"]["result"])
```

**Demo realism:** prod gets almost no organic traffic, so at 10% the canary sees ~0 requests and the analysis would be INCONCLUSIVE. Run a small load generator during the bake (`scripts/load.py` hitting `$PROD_URL`). Tag-URL traffic also counts toward the canary's `revision_name`. For a dramatic rollback demo, add a GitLab Feature Flag or env var (`FAULT_RATE`) that makes the new revision return 500s.

### 4.5 MCP servers for the monitoring agent

**Google managed remote MCP servers** (supported-products page last updated 2026-10-06):

- Endpoints: `https://monitoring.googleapis.com/mcp`, `https://run.googleapis.com/mcp` and `https://logging.googleapis.com/mcp`. Transport is Streamable HTTP. The Monitoring server "is enabled when you enable the Cloud Monitoring API" (`gcloud services enable monitoring.googleapis.com`).
- Auth: OAuth 2.0 with IAM. Roles are **`roles/mcp.toolUser`** (permission `mcp.tools.call`) plus `roles/monitoring.admin` per the docs. Whether `monitoring.viewer` is enough for the read-only tools is **UNVERIFIED**. The Monitoring MCP server "accepts API keys", but API keys are long-lived, so avoid them.
- Scopes: `https://www.googleapis.com/auth/monitoring`.
- The docs note that MCP version `2026-07-28` is stateless (no `initialize` handshake or `Mcp-Session-Id`).
- Live `tools/list` probe on 2026-10-09 (no auth needed for listing):

  ```bash
  curl -s https://monitoring.googleapis.com/mcp -H 'content-type: application/json' \
    -H 'accept: application/json, text/event-stream' --data '{"method":"tools/list","jsonrpc":"2.0","id":1}'
  ```

  - Monitoring tools (all `readOnlyHint: true`):
    - `list_timeseries`: required `name`, `filter`, `interval`, `view` (`FULL|HEADERS`); optional `aggregation`, `secondaryAggregation`, `orderBy`, `pageSize`, `pageToken`.
    - `query_range` (PromQL): required `name` = `projects/ID`; optional `query`, `start`, `end`, `step`, `location` (must be `global`), `timeout`.
    - Also `get_alert_policy`, `list_alert_policies`, `get_alert`, `list_alerts`, `list_metric_descriptors`, `list_dashboards`, `get_dashboard`.
  - Cloud Run tools: `get_service`, `list_services`, `deploy_service_from_image`, `deploy_service_from_archive`, `deploy_service_from_file_contents`. **There is no update-traffic or rollback tool**, so do rollbacks with `gcloud` or the Admin API (3.1, 3.2).
- Local alternative: `googleapis/gcloud-mcp` → `observability-mcp`, a stdio server using ADC. It is preview ("not an officially supported Google product"). Tools: `list_log_entries`, `list_time_series`, `list_alert_policies`, `list_traces`, `get_trace`, `list_group_stats`, and more.

**Wiring into GitLab Duo (constraints; this needs a decision):**

- **AI Catalog MCP servers** (`doc/user/gitlab_duo/model_context_protocol/ai_catalog_mcp_servers.md`) are an **Experiment** behind feature flag `ai_catalog_mcp_servers`. On GitLab.com they are **centrally managed**: "Arbitrary URLs are not allowed" ("vetted or partner" only). The listed servers are Linear, Atlassian and Context7. HTTP only; auth is None or OAuth (DCR). So you **cannot** attach `monitoring.googleapis.com/mcp` to a custom agent on GitLab.com today unless GitLab adds it. Issue 591969 tracks proposals.
- **IDE and GitLab Duo CLI MCP clients** read `.gitlab/duo/mcp.json` (workspace) or `~/.gitlab/duo/mcp.json` with `{"mcpServers": {"x": {"type": "stdio"|"http"|"sse", ...}}}`. That makes the demo path: run the **Duo CLI in headless mode** (`duo run --goal "..."`, which "Bypasses manual tool approvals") in a CI job. Use a stdio `observability-mcp` server that inherits `GOOGLE_APPLICATION_CREDENTIALS` from WIF. The catch: the Duo CLI needs `GITLAB_TOKEN`/`GITLAB_OAUTH_TOKEN` (a PAT with `api` scope), which is a long-lived GitLab secret. Whether `mcp.json` supports custom auth headers for HTTP servers is **UNVERIFIED**; none are documented.
- **Pragmatic option for custom flows:** the flow's agent runs `scripts/canary_check.py` and the rollback script from the flow job, which has WIF via `agent-config.yml` `id_tokens` (1.6). The "MCP" story is then told through the IDE or Duo CLI config pointing at Google's managed Monitoring MCP server. Whether custom flow agents have a shell/run-command tool is **UNVERIFIED** here (another research topic).
- Bonus: Terraform `google_cloud_run_v2_service` supports `functional_type = "FUNCTIONAL_TYPE_MCP_SERVER"` (google-beta) for hosting your own MCP server on Cloud Run, for example a tiny `riskgate-ops` MCP with `get_canary_health` and `rollback` tools.

---

## 5. Terraform (google provider 8.x) with GitLab-managed state

The provider is at **8.6.0** (2026-10-06). The v8 upgrade guide has no breaking changes for the resources below. The `google_cloud_run_v2_worker_pool` changes are not relevant.

### 5.1 `infra/main.tf`

```hcl
terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 8.0" }
  }
  backend "http" {}   # GitLab-managed state (OpenTofu component / gitlab-tofu fills in address+auth)
}

variable "project_id"          { type = string }
variable "gitlab_project_id"   { type = string }   # numeric, as string (claims are strings)
variable "gitlab_namespace_id" { type = string }
variable "region" {
  type    = string
  default = "us-central1"
}
variable "placeholder_image" {
  type    = string
  default = "us-docker.pkg.dev/cloudrun/container/hello"
}

provider "google" {
  project = var.project_id
  region  = var.region
}

data "google_project" "this" {}

locals {
  apis = toset([
    "run.googleapis.com", "artifactregistry.googleapis.com", "iam.googleapis.com",
    "iamcredentials.googleapis.com", "sts.googleapis.com", "monitoring.googleapis.com",
    "logging.googleapis.com", "firestore.googleapis.com", "cloudresourcemanager.googleapis.com",
  ])
  envs = { staging = "ledger-staging", prod = "ledger-prod" }
}

resource "google_project_service" "apis" {
  for_each           = local.apis
  service            = each.value
  disable_on_destroy = false
}

# ---------- Artifact Registry ----------
resource "google_artifact_registry_repository" "images" {
  location               = var.region
  repository_id          = "riskgate"
  format                 = "DOCKER"
  description            = "RiskGate / Autonomy Ledger images"
  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "keep-last-10"
    action = "KEEP"
    most_recent_versions { keep_count = 10 }
  }
  cleanup_policies {
    id     = "delete-older-than-14d"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "14d"
    }
  }
  depends_on = [google_project_service.apis]
}

# ---------- Service accounts ----------
resource "google_service_account" "runtime" {
  account_id   = "ledger-runtime"
  display_name = "Autonomy Ledger runtime (Cloud Run)"
}
resource "google_service_account" "deployer" {
  account_id   = "riskgate-deployer"
  display_name = "GitLab CI deployer (WIF, protected refs)"
}
resource "google_service_account" "agent" {
  account_id   = "riskgate-agent"
  display_name = "GitLab Duo monitoring agent (WIF, duo_workflow jobs)"
}

# ---------- Workload Identity Federation ----------
resource "google_iam_workload_identity_pool" "gitlab" {
  workload_identity_pool_id = "gitlab-riskgate"     # 'gcp-' prefix is reserved
  display_name              = "GitLab.com RiskGate"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "gitlab" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.gitlab.workload_identity_pool_id
  workload_identity_pool_provider_id = "gitlab-com"
  display_name                       = "gitlab.com OIDC"
  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.project_id"    = "assertion.project_id"
    "attribute.namespace_id"  = "assertion.namespace_id"
    "attribute.ref_protected" = "assertion.ref_protected"
    "attribute.job_source"    = "assertion.job_source"
  }
  attribute_condition = "assertion.namespace_id == \"${var.gitlab_namespace_id}\" && assertion.project_id == \"${var.gitlab_project_id}\""
  oidc {
    issuer_uri = "https://gitlab.com"
    # allowed_audiences omitted -> aud must be "https://iam.googleapis.com/<provider .name>"
  }
}

locals {
  pool = google_iam_workload_identity_pool.gitlab.name   # projects/<NUM>/locations/global/workloadIdentityPools/gitlab-riskgate
}

resource "google_service_account_iam_member" "deployer_wif" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${local.pool}/attribute.ref_protected/true"
}
resource "google_service_account_iam_member" "agent_wif" {
  service_account_id = google_service_account.agent.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${local.pool}/attribute.job_source/duo_workflow"   # UNVERIFIED claim value in flow jobs
}

# ---------- Firestore (ledger DB) ----------
resource "google_firestore_database" "default" {
  name            = "(default)"            # only the (default) DB gets the free quota
  location_id     = var.region
  type            = "FIRESTORE_NATIVE"
  deletion_policy = "ABANDON"
  depends_on      = [google_project_service.apis]
}

resource "google_project_iam_member" "runtime_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = google_service_account.runtime.member
}

# ---------- Cloud Run services (staging + prod) ----------
resource "google_cloud_run_v2_service" "ledger" {
  for_each            = local.envs
  name                = each.value
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"
  labels              = { app = "autonomy-ledger", env = each.key }

  template {
    service_account                  = google_service_account.runtime.email
    max_instance_request_concurrency = 80
    timeout                          = "30s"
    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }
    containers {
      image = var.placeholder_image
      ports { container_port = 8080 }
      env {
        name  = "LEDGER_ENV"
        value = each.key
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true      # must be explicit once `resources` is set (request-based billing)
        startup_cpu_boost = true
      }
      startup_probe {
        tcp_socket { port = 8080 }
        period_seconds    = 3
        failure_threshold = 10
        timeout_seconds   = 2
      }
      liveness_probe {
        http_get { path = "/health" }
        period_seconds = 30
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client, client_version,
      template[0].containers[0].image,
      template[0].revision,
      template[0].labels, template[0].annotations,
      traffic,
    ]
  }
  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_service_iam_member" "public" {
  for_each = google_cloud_run_v2_service.ledger
  project  = each.value.project
  location = each.value.location
  name     = each.value.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}
# (alternative: `invoker_iam_disabled = true` on the service)

# ---------- Deployer permissions ----------
resource "google_cloud_run_v2_service_iam_member" "deployer_run" {
  for_each = google_cloud_run_v2_service.ledger
  project  = each.value.project
  location = each.value.location
  name     = each.value.name
  role     = "roles/run.developer"
  member   = google_service_account.deployer.member
}
resource "google_service_account_iam_member" "deployer_actas_runtime" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deployer.member
}
resource "google_artifact_registry_repository_iam_member" "deployer_push" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.deployer.member
}
resource "google_project_iam_member" "deployer_monitoring" {
  project = var.project_id
  role    = "roles/monitoring.viewer"
  member  = google_service_account.deployer.member
}

# ---------- Monitoring agent permissions (read + prod rollback) ----------
resource "google_project_iam_member" "agent_roles" {
  for_each = toset(["roles/monitoring.viewer", "roles/run.viewer", "roles/logging.viewer", "roles/mcp.toolUser"])
  project  = var.project_id
  role     = each.value
  member   = google_service_account.agent.member
}
resource "google_cloud_run_v2_service_iam_member" "agent_rollback_prod" {
  project  = google_cloud_run_v2_service.ledger["prod"].project
  location = google_cloud_run_v2_service.ledger["prod"].location
  name     = google_cloud_run_v2_service.ledger["prod"].name
  role     = "roles/run.developer"
  member   = google_service_account.agent.member
}
resource "google_service_account_iam_member" "agent_actas_runtime" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.agent.member
}

output "wif_provider"   { value = google_iam_workload_identity_pool_provider.gitlab.name }
output "wif_audience"   { value = "https://iam.googleapis.com/${google_iam_workload_identity_pool_provider.gitlab.name}" }
output "deployer_sa"    { value = google_service_account.deployer.email }
output "agent_sa"       { value = google_service_account.agent.email }
output "project_number" { value = data.google_project.this.number }
output "service_urls"   { value = { for k, s in google_cloud_run_v2_service.ledger : k => s.uri } }
```

Notes:

- `roles/mcp.toolUser` is the role named in Google's MCP docs. Whether it exists as a grantable predefined role in your project (it may need an API enabled first) is **UNVERIFIED**.
- The Terraform CI identity also needs a service account, e.g. `riskgate-terraform`, bound to `attribute.ref_protected/true`. It needs rights to create everything above: `roles/run.admin`, `roles/artifactregistry.admin`, `roles/iam.serviceAccountAdmin`, `roles/iam.workloadIdentityPoolAdmin`, `roles/resourcemanager.projectIamAdmin`, `roles/serviceusage.serviceUsageAdmin`, `roles/datastore.owner`. For a hackathon, `roles/owner` restricted to protected refs is acceptable.

### 5.2 Bootstrap (chicken-and-egg) and CI

1. **Locally** (human Owner): run `gcloud auth application-default login`, then initialise against GitLab-managed state with `glab opentofu init default` (glab ≥ 1.66, GitLab 18.3+). Or use plain `tofu init` / `terraform init`, as in GitLab docs:

   ```bash
   TF_ADDRESS="https://gitlab.com/api/v4/projects/${GITLAB_PROJECT_ID}/terraform/state/default"
   tofu init -backend-config=address=${TF_ADDRESS} -backend-config=lock_address=${TF_ADDRESS}/lock \
     -backend-config=unlock_address=${TF_ADDRESS}/lock -backend-config=username=${TF_USERNAME} \
     -backend-config=password=${TF_PASSWORD} -backend-config=lock_method=POST \
     -backend-config=unlock_method=DELETE -backend-config=retry_wait_min=5
   tofu apply -var project_id=... -var gitlab_project_id=... -var gitlab_namespace_id=...
   ```

   `TF_PASSWORD` is a short-lived PAT used only once. Revoke it afterwards.
2. **CI** (keyless after bootstrap), using the OpenTofu component (latest **4.9.0**, 2026-08-31, default `opentofu_version` 1.12.6):

   ```yaml
   include:
     - component: gitlab.com/components/opentofu/validate-plan-apply@4.9.0
       inputs:
         root_dir: infra
         state_name: default
         enable_id_tokens: true          # extends hidden job .gitlab-tofu:id_tokens
         # id_tokens_setup_script defaults to .gitlab/ci/setup-id-tokens.sh (sourced in before_script)

   .gitlab-tofu:id_tokens:
     id_tokens:
       GCP_ID_TOKEN:
         aud: https://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/gitlab-riskgate/providers/gitlab-com
     variables:
       TF_VAR_project_id: riskgate-demo
       TF_VAR_gitlab_project_id: "87654321"
       TF_VAR_gitlab_namespace_id: "12345678"
   ```

   ```sh
   # .gitlab/ci/setup-id-tokens.sh  (sourced; writes the WIF credential file for the google provider)
   echo "$GCP_ID_TOKEN" > /tmp/gcp_id_token.jwt
   cat > /tmp/gcp_wif.json <<EOF
   {"type":"external_account","audience":"//iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/gitlab-riskgate/providers/gitlab-com","subject_token_type":"urn:ietf:params:oauth:token-type:jwt","token_url":"https://sts.googleapis.com/v1/token","credential_source":{"file":"/tmp/gcp_id_token.jwt"},"service_account_impersonation_url":"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/riskgate-terraform@riskgate-demo.iam.gserviceaccount.com:generateAccessToken"}
   EOF
   export GOOGLE_APPLICATION_CREDENTIALS=/tmp/gcp_wif.json
   ```

   - Component README: the `.gitlab-tofu:id_tokens` job "should only contain the `id_tokens` field, the rest may be overridden". It recommends `id_tokens`, `secrets` and `variables`.
   - GitLab notes that `auto_define_backend` defaults to `false`. Keep `backend "http" {}` in code.
   - Whether `TF_VAR_*` variables placed in the base job survive into the component jobs is **UNVERIFIED**. Project-level CI/CD variables are the safe fallback for these non-secret IDs.
3. Destroying and recreating a pool with the same ID within ~30 days fails because of soft-delete (**UNVERIFIED** exact window). Don't `destroy` the WIF resources casually.

### 5.3 Costs / free tier (Google free-features page, 2026-10-07; Cloud Run pricing page)

| Item | Free usage per month | RiskGate impact |
|---|---|---|
| Cloud Run (request-based billing) | 180,000 vCPU-s, 360,000 GiB-s, **2M requests**, 1 GB North America egress. Aggregated per billing account, applied as a discount on Tier-1 pricing (`us-central1` is Tier 1). | ~$0 with `min_instance_count = 0`. A min instance is billed for idle time, so avoid it. |
| Artifact Registry | **0.5 GB** storage | A python-slim app image is roughly 60–100 MB compressed (estimate), so the cleanup policy matters. |
| Firestore (Standard) | 1 GiB stored, 50,000 reads, 20,000 writes and 20,000 deletes **per day**, 10 GiB egress; "exactly one free database per project" (named DBs are billed) | Free for the demo. |
| Cloud Monitoring API reads | first 1M time series returned | Free. |
| Logging | first 50 GiB per project | Free. |
| Secret Manager | 6 active secret versions, 10k accesses | Not needed (keyless). |
| Cloud Build | 2,500 build-min (e2-standard-2) | Not used; we build on GitLab runners. |
| **New customers** | **$300 credit over 90 days** (Free Trial) | Covers any overage. Billing must be enabled; MCP and remote repositories require billing. |

Expected total for the hackathon: about **$0–2**. Add a budget alert in the console as a safety net.

---

## 6. Minimal Cloud Run-friendly FastAPI container

Requirements from the Cloud Run container contract (last updated 2026-10-07):

- Listen on **`0.0.0.0`** (not 127.0.0.1) on **`$PORT`**, which defaults to 8080 and is injected into the ingress container.
- **SIGTERM, then a 10 s grace period, then SIGKILL.**
- The filesystem is **in-memory** and does not persist.
- Env vars `K_SERVICE`, `K_REVISION` and `K_CONFIGURATION` are set.
- Multi-arch images must include `linux/amd64`.
- HTTP probe endpoints are publicly reachable.
- Avoid paths ending in `z`.

Pinned versions are all at least 2 weeks old: fastapi 0.141.1 (2026-07-29), uvicorn 0.53.0 (2026-09-14), google-cloud-firestore 2.31.0 (2026-09-17).

`requirements.txt`

```
fastapi==0.141.1
uvicorn[standard]==0.53.0
google-cloud-firestore==2.31.0
```

`Dockerfile`

```dockerfile
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PORT=8080
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app/ app/
ARG GIT_SHA=dev
ENV GIT_SHA=${GIT_SHA}
RUN useradd --uid 10001 --no-create-home appuser
USER 10001
EXPOSE 8080
# exec -> uvicorn is PID 1 and receives SIGTERM; one worker per instance (Cloud Run scales instances)
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1 --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 8"]
```

`app/main.py`

```python
import json, os, sys
from fastapi import FastAPI

app = FastAPI(title="Autonomy Ledger")
REVISION = os.getenv("K_REVISION", "local")

def log(severity: str, msg: str, **kw):        # Cloud Logging parses JSON lines on stdout
    print(json.dumps({"severity": severity, "message": msg, "revision": REVISION, **kw}), file=sys.stdout, flush=True)

@app.get("/health")                              # NOT /healthz (reserved-path risk)
def health():
    return {"status": "ok"}

@app.get("/version")                             # proves which revision served the request (canary demo)
def version():
    return {"service": os.getenv("K_SERVICE"), "revision": REVISION, "git_sha": os.getenv("GIT_SHA", "dev")}
```

`.dockerignore`: `.git`, `.venv`, `__pycache__`, `tests/`, `infra/`, `*.md`.

---

## 7. Ledger storage: Firestore vs SQLite-on-Cloud-Run

- **SQLite on the container filesystem: no.** The filesystem is in-memory, "Data written to the file system doesn't persist when the instance stops". Each instance and revision would have its own DB, and canary and stable would diverge.
- **SQLite on a Cloud Storage volume mount: no.** "Cloud Storage FUSE does not provide concurrency control for multiple writes (file locking) to the same file ... the last write wins". SQLite on top of it is unsafe with more than one instance or revision, which is exactly what a canary creates.
- Litestream to GCS or Cloud SQL could work, but they add moving parts. Cloud SQL also has a non-zero monthly cost.
- **Recommendation: Firestore Native, the `(default)` database.** It is serverless, survives revisions and instances, is shared by the canary and stable revisions, and is free-tier eligible. Auth comes from the runtime SA (`roles/datastore.user`), so no keys. Use **one collection per environment**, because only one free DB exists per project.

```python
# app/ledger.py
import os
from google.cloud import firestore

_db = firestore.Client()   # project from GOOGLE_CLOUD_PROJECT / metadata server; honors FIRESTORE_EMULATOR_HOST locally
COLL = os.getenv("LEDGER_COLLECTION", f"ledger-{os.getenv('LEDGER_ENV', 'dev')}")

def append(entry: dict) -> str:
    ref = _db.collection(COLL).document()
    ref.set({**entry, "created_at": firestore.SERVER_TIMESTAMP})
    return ref.id

def recent(limit: int = 50) -> list[dict]:
    q = _db.collection(COLL).order_by("created_at", direction=firestore.Query.DESCENDING).limit(limit)
    return [{"id": d.id, **d.to_dict()} for d in q.stream()]
```

- For local runs and tests: `gcloud emulators firestore start --host-port=localhost:8081` with `FIRESTORE_EMULATOR_HOST=localhost:8081`, or an in-memory repository fake for unit tests.
- Risk-gate insight: canary and stable share the same data, so **schema or data-shape changes must be backward compatible (expand/contract)**. "Touches `app/ledger.py` or the data model" is a good hard signal to raise the risk score.

---

## 8. Additional gotchas

- `gcloud run deploy --image TAG` resolves to a digest at deploy time. Deploying `@sha256:` explicitly makes SBOM, cosign and release evidence line up.
- `gcloud run services describe` uses Knative v1 field names: `status.latestCreatedRevisionName`, `status.traffic[].revisionName/percent/tag/url`. The v2 API and Terraform use `traffic_statuses` and `uri`.
- Grant the deployer `roles/run.developer`, **not** `run.admin`. Do IAM in Terraform.
- Cloud Run needs `roles/iam.serviceAccountUser` on the runtime SA for any principal that deploys or updates the service.
- An org policy (Domain Restricted Sharing) can block `allUsers`. Personal or no-org projects are fine.
- Flow jobs read `agent-config.yml` only from the **default branch**, so the WIF audience and network policy changes must be merged first.
- On a public repo, keep `ref_protected == "true"` on the deployer binding. MR pipelines from feature branches and forks then cannot touch GCP.
- Hosted runner tags: use `saas-linux-small-amd64` (default) for dind. `gitlab-org`-tagged runners are not privileged.

## 9. UNVERIFIED items

1. The exact CEL expression `attribute.ci_trust = assertion.job_source == "duo_workflow" ? ... : ...` works as written.
2. Flow-job ID tokens actually carry `job_source = "duo_workflow"`, and the `ref_protected` value for workload refs.
3. Env vars exported in `agent-config.yml` `setup_script` are visible to the agent's later tool executions.
4. An AR remote repository with upstream `https://registry.gitlab.com` works anonymously for a public GitLab project.
5. `gcloud run deploy --no-traffic` fails when creating a brand-new service.
6. The Python `run_v2.TrafficTarget(type_=...)` field naming, and that `update_mask=["traffic"]` is honored.
7. `roles/monitoring.viewer` suffices for the read-only Monitoring MCP tools (docs say `monitoring.admin`). `roles/mcp.toolUser` grantability.
8. Duo CLI `mcp.json` supports auth headers for HTTP MCP servers (not documented).
9. The GitLab ID token lifetime (for long bake jobs).
10. The WIF pool ID reuse window after deletion.
11. `TF_VAR_*` in `.gitlab-tofu:id_tokens` variables propagating into component jobs.
12. The hackathon group tier, which decides whether protected-environment deployment approvals (Premium/Ultimate) are available.

## 10. Sources

- Google: WIF with deployment pipelines (GitLab SaaS sections; last updated 2026-10-08): https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines
- Google: gcloud `iam workload-identity-pools create-cred-config`: https://docs.cloud.google.com/sdk/gcloud/reference/iam/workload-identity-pools/create-cred-config
- Google: gcloud `auth login` (`--cred-file`): https://docs.cloud.google.com/sdk/gcloud/reference/auth/login
- GitLab: Configure OIDC with GCP WIF: https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/cloud_services/google_cloud/_index.md (docs.gitlab.com/ci/cloud_services/google_cloud/)
- GitLab: ID token payload: https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/secrets/id_token_authentication.md
- GitLab: Job sources (`duo_workflow`): https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/jobs/_index.md
- GitLab: `identity` / `id_tokens` keywords: https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/yaml/_index.md
- GitLab: Google Cloud IAM integration: https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/integration/google_cloud_iam.md
- GitLab: Google Artifact Management: https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/project/integrations/google_artifact_management.md
- GitLab reference project (OIDC + Terraform): https://gitlab.com/guided-explorations/gcp/configure-openid-connect-in-gcp
- Google GitLab components (archived): https://gitlab.com/google-gitlab-components/cloud-run , https://gitlab.com/google-gitlab-components/artifact-registry , https://gitlab.com/google-gitlab-components/cloud-sdk
- GitLab Duo flow execution, ID tokens, agent-config, variables, sandbox: https://gitlab.com/gitlab-org/gitlab/-/tree/master/doc/user/duo_agent_platform/flows/execution and https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/duo_agent_platform/environment_sandbox.md
- GitLab MCP clients / AI Catalog MCP servers / Duo CLI headless: https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/gitlab_duo/model_context_protocol/mcp_clients.md , .../ai_catalog_mcp_servers.md , https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/gitlab_duo_cli/use.md
- GitLab hosted Linux runners (dind/privileged): https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/runners/hosted_runners/linux.md
- Cloud Run: deploying images / supported registries (2026-10-07): https://docs.cloud.google.com/run/docs/deploying
- Artifact Registry remote repos (2026-10-07): https://docs.cloud.google.com/artifact-registry/docs/repositories/remote-repo and https://docs.cloud.google.com/artifact-registry/docs/repositories/remote-overview
- Artifact Registry Docker auth (`oauth2accesstoken`, 2026-10-08): https://docs.cloud.google.com/artifact-registry/docs/docker/authentication
- Cloud Run rollouts/rollbacks/traffic (2026-10-07): https://docs.cloud.google.com/run/docs/rollouts-rollbacks-traffic-migration
- gcloud run deploy (2026-09-29): https://docs.cloud.google.com/sdk/gcloud/reference/run/deploy ; update-traffic (2026-05-27): https://docs.cloud.google.com/sdk/gcloud/reference/run/services/update-traffic
- Cloud Run URLs (deterministic/tag URL): https://docs.cloud.google.com/run/docs/triggering/https-request
- Cloud Run container contract (2026-10-07): https://docs.cloud.google.com/run/docs/container-contract ; known issues (reserved paths): https://docs.cloud.google.com/run/docs/known-issues ; health checks: https://docs.cloud.google.com/run/docs/configuring/healthchecks
- Cloud Run GCS volume mounts (no locking): https://docs.cloud.google.com/run/docs/configuring/services/cloud-storage-volume-mounts
- GCP metrics list (run.googleapis.com, 2026-10-08): https://docs.cloud.google.com/monitoring/api/metrics_gcp_p_z ; monitored resources: https://docs.cloud.google.com/monitoring/api/resources
- Monitoring aggregation semantics: https://github.com/googleapis/googleapis/blob/master/google/monitoring/v3/common.proto
- Python samples: https://github.com/GoogleCloudPlatform/python-docs-samples/blob/main/monitoring/snippets/v3/cloud-client/snippets.py
- PromQL in Cloud Monitoring (2026-10-08): https://docs.cloud.google.com/monitoring/promql/promql-mapping ; Prometheus HTTP API: https://docs.cloud.google.com/stackdriver/docs/managed-prometheus/query-api-ui
- Cloud Monitoring remote MCP server (2026-10-08): https://docs.cloud.google.com/monitoring/docs/use-monitoring-mcp ; MCP reference: https://docs.cloud.google.com/monitoring/api/ref_v3/mcp ; supported products: https://docs.cloud.google.com/mcp/supported-products ; enable: https://docs.cloud.google.com/mcp/enable-disable-mcp-servers
- gcloud-mcp / observability-mcp: https://github.com/googleapis/gcloud-mcp/tree/main/packages/observability-mcp ; Cloud Run MCP: https://github.com/GoogleCloudPlatform/cloud-run-mcp
- Cloud Run v2 API proto: https://github.com/googleapis/googleapis/blob/master/google/cloud/run/v2/service.proto
- Terraform google provider docs (v8.6.0): https://github.com/hashicorp/terraform-provider-google/tree/main/website/docs/r (cloud_run_v2_service, cloud_run_v2_service_iam, iam_workload_identity_pool(_provider), artifact_registry_repository, firestore_database, google_service_account, google_project_service) ; v8 upgrade guide: .../website/docs/guides/version_8_upgrade.html.markdown
- GitLab-managed OpenTofu state: https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/infrastructure/iac/terraform_state.md ; OpenTofu component: https://gitlab.com/components/opentofu
- Free tier / $300 trial (2026-10-07): https://docs.cloud.google.com/free/docs/free-cloud-features ; Cloud Run pricing: https://cloud.google.com/run/pricing ; Firestore pricing: https://cloud.google.com/firestore/pricing
