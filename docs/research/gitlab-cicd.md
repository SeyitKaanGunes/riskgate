# GitLab CI/CD (GitLab.com SaaS, Oct 2026) — DevSecOps pipeline reference for RiskGate

Research date: **2026-10-09**. Primary sources: raw Markdown of `gitlab-org/gitlab` `master` docs (`doc/**`) and CI templates
(`lib/gitlab/ci/templates/**`) fetched on 2026-10-09 (docs reference features up to **GitLab 19.5**), CI/CD component repos under
`gitlab.com/components/*`, `gitlab-org/cli` (glab **v1.122.0**, released 2026-10-09), GitHub repos for sigstore/cosign, anchore/syft,
Unleash python SDK, GoogleContainerTools/kaniko. Anything not confirmed from a primary source is marked **UNVERIFIED**.

---

## 0. TL;DR (decisions for the build)

| Topic | Recommendation |
|---|---|
| Container build | `docker:29.9-cli` + `docker:29.9-dind` service on GitLab.com hosted runners (`saas-linux-*` runners run **privileged**). Alternative without daemon: `moby/buildkit:rootless` (`buildctl-daemonless.sh`). **Do not use Kaniko** (GoogleContainerTools/kaniko archived June 2025; GitLab doc page "Use kaniko… (removed)"). |
| SAST / Secrets / IaC / Container | Stable templates `Jobs/SAST.gitlab-ci.yml`, `Jobs/Secret-Detection.gitlab-ci.yml`, `Jobs/SAST-IaC.gitlab-ci.yml`, `Jobs/Container-Scanning.gitlab-ci.yml` (Free to run; MR widget / vuln report = **Ultimate**). |
| Dependency scanning | `Jobs/Dependency-Scanning.v2.gitlab-ci.yml` (SBOM-based, GA in 19.0, **Ultimate only**). Gemnasium-based DS deprecated (17.9), removal planned 20.0. Commit a lockfile (`uv.lock`, `poetry.lock`, or pip-compile `requirements.txt`). |
| MR pipelines | Set `AST_ENABLE_MR_PIPELINES: "true"` globally + `workflow:rules` that switch branch→MR pipelines. (DS v2 already defaults to MR pipelines; the others default to branch pipelines.) |
| SBOM | DS v2 emits `gl-sbom-*.cdx.json` (reported as `cyclonedx`); container scanning emits `gl-sbom-report.cdx.json`. If using syft, force **`cyclonedx-json@1.6`** (syft defaults to CycloneDX **1.7**; GitLab ingests 1.4/1.5/1.6). `artifacts:reports:cyclonedx` is **Ultimate**. |
| Signing | Keyless cosign with `id_tokens: SIGSTORE_ID_TOKEN: aud: sigstore`, sign the **digest**, in the same job as build/push. Verify with `--certificate-identity "${CI_PROJECT_URL}//.gitlab-ci.yml@refs/heads/main"` (double slash!). |
| Releases | `release:` keyword now runs **glab** (`image: registry.gitlab.com/gitlab-org/cli:latest`); release-cli deprecated 18.0, removal 20.0. Notes from file: `release:description: './CHANGELOG.md'` or `glab release create v1.2.3 -F notes.md`. |
| Auto-merge | `PUT /projects/:id/merge_requests/:iid/merge` with `auto_merge=true` (+ `sha`). `merge_when_pipeline_succeeds` deprecated 17.11. **CI_JOB_TOKEN cannot do this** → needs PAT/project/group access token or service account token with `api`. |
| IaC state | OpenTofu CI/CD component `gitlab.com/components/opentofu/validate-plan-apply@4.9.0` (OpenTofu 1.12.6 default); GitLab no longer ships Terraform templates. State locking/apply needs **Maintainer** on the token's user. |
| Autonomy gating in CI | Score in a job → generate a **dynamic child pipeline** whose prod job is automatic (low), `when: manual` (medium) or absent (high). Reason: **dotenv variables cannot be used in `rules:`**. |
| Tokens | `CI_JOB_TOKEN`: registry, packages, releases, deployments, environments, read MR. It **cannot** merge, comment, label, approve, change feature flags. On GitLab.com, **project access tokens require Premium/Ultimate** (trial: 1 token). |

Tier cheat-sheet (GitLab.com):

| Feature | Free | Premium | Ultimate |
|---|---|---|---|
| Run SAST / secret detection / IaC / container scanning jobs + download JSON | yes | yes | yes |
| Findings in MR widget, pipeline Security tab, vulnerability report, dependency list | – | – | **yes** |
| Dependency scanning (any form), DAST, `cyclonedx` report ingestion, GitLab Advanced SAST | – | – | **yes** |
| Scan execution / MR approval / pipeline execution policies (security policy project) | – | – | **yes** |
| Compliance framework labels | – | yes | yes (enforcement via policies, requirements/controls = Ultimate) |
| Protected environments, deployment approvals, MR approval-rule API | – | **yes** | yes |
| External status checks, Auto Rollback on alert | – | – | **yes** |
| Feature flags | yes (50/project) | 150 | 200 |
| Project access tokens on GitLab.com | – | **yes** | yes |

---

## 1. Security scanning

All scanner jobs need a `test` stage and Linux amd64 Docker/Kubernetes runners (GitLab.com hosted runners OK).
Do not mix stable and `latest` templates (causes duplicate MR + branch pipelines).

### 1.1 SAST
Source: `doc/user/application_security/sast/_index.md`, template `lib/gitlab/ci/templates/Jobs/SAST.gitlab-ci.yml`.

```yaml
include:
  - template: Jobs/SAST.gitlab-ci.yml          # stable template
  # or CI/CD component (latest tag 3.5.0):
  # - component: gitlab.com/components/sast/sast@3.5.0
variables:
  SAST_EXCLUDED_PATHS: "spec, test, tests, tmp"  # default value
  GITLAB_ADVANCED_SAST_ENABLED: "true"           # Ultimate only; cross-file analysis (Python supported)
```
- Python is scanned by `semgrep-sast` (image `$SECURE_ANALYZERS_PREFIX/semgrep:6`); with Ultimate + `GITLAB_ADVANCED_SAST_ENABLED`, `gitlab-advanced-sast` (image tag `2`) takes `*.py` and Semgrep excludes them.
- Job names: `semgrep-sast`, `gitlab-advanced-sast`, `kubesec-sast` (opt-in `SCAN_KUBERNETES_MANIFESTS`), etc. Override by redeclaring the job name after the include.
- Report: `artifacts:reports:sast: gl-sast-report.json` (artifacts have `access: 'developer'`).
- Feature tier table (doc): basic scanning + downloadable JSON = Free/Premium; "New findings in merge request reports", vulnerability management, Advanced SAST, ruleset customization, Duo false-positive detection = **Ultimate**.

### 1.2 Pipeline secret detection
Source: `doc/user/application_security/secret_detection/pipeline/_index.md`, template `Jobs/Secret-Detection.gitlab-ci.yml`.

```yaml
include:
  - template: Jobs/Secret-Detection.gitlab-ci.yml
  # or: - component: gitlab.com/components/secret-detection/secret-detection@2.4.0
```
- Job `secret_detection`, image `$SECURE_ANALYZERS_PREFIX/secrets:7`, `GIT_DEPTH: "50"`, report `gl-secret-detection-report.json`.
- Historic scan: run pipeline with `SECRET_DETECTION_HISTORIC_SCAN=true`. Limit range: `SECRET_DETECTION_LOG_OPTIONS: "--max-count=50"`.
- MR widget, Security tab, vuln report, custom rulesets, policies = **Ultimate**.

### 1.3 Dependency scanning (v2 template = SBOM-based)
Source: `doc/user/application_security/dependency_scanning/_index.md`, `.../dependency_scanning_sbom/_index.md`, template `Jobs/Dependency-Scanning.v2.gitlab-ci.yml`.

- **Tier: Ultimate** (whole feature). GA in GitLab 19.0. Gemnasium DS deprecated 17.9, "proposed for removal in GitLab 20.0". Malware advisory matching GA in 19.5.
- Recommended include (doc: "We strongly suggest you enable the dependency scanning feature using the `v2` template"):

```yaml
include:
  - template: Jobs/Dependency-Scanning.v2.gitlab-ci.yml
    inputs:                      # optional spec inputs (template uses spec:inputs)
      stage: test
      include_dev_dependencies: false
      max_scan_depth: 2
      # disabled_resolution_jobs: "python"
```
Alternatives: `component: $CI_SERVER_FQDN/components/dependency-scanning/main@1` (GA 18.8; latest tag 2.1.1 — check catalog for major), or `Jobs/Dependency-Scanning.latest.gitlab-ci.yml` + `DS_ENFORCE_NEW_ANALYZER: 'true'` (not stable).
- Job `dependency-scanning`, image `registry.gitlab.com/security-products/dependency-scanning:2`. Python resolution job `dependency-scanning:python-resolution` runs in `.pre` when only a manifest exists.
- Outputs: `gl-sbom-<package-type>-<package-manager>.cdx.json` next to each lockfile (uploaded as `cyclonedx`), plus `gl-dependency-scanning-report.json` (`dependency_scanning` report).
- Python inputs supported: `uv.lock`, `poetry.lock` (v1/v2), pip-compile `requirements.txt`, `pipdeptree.json`, `Pipfile.lock`, `pipenv.graph.json`; plain `requirements.txt` → dependency resolution or manifest fallback. **For the FastAPI app commit `uv.lock` (or `poetry.lock`).**
- Default **runs in MR pipelines** (`AST_ENABLE_MR_PIPELINES` null is treated as true). Set `AST_ENABLE_MR_PIPELINES: "false"` to use branch pipelines only.
- Soft throttle: 50 SBOM scans/hour/project.
- Useful vars: `DS_EXCLUDED_PATHS`, `DS_MAX_DEPTH`, `DS_INCLUDE_DEV_DEPENDENCIES`, `DS_SKIP_IF_NO_SUPPORTED_FILES`, `DEPENDENCY_SCANNING_DISABLED`.

### 1.4 Container scanning (Trivy)
Source: `doc/user/application_security/container_scanning/_index.md`, template `Jobs/Container-Scanning.gitlab-ci.yml`.

```yaml
include:
  - template: Jobs/Container-Scanning.gitlab-ci.yml
  # or: - component: gitlab.com/components/container-scanning/container-scanning@5.2.0
  #       inputs: { cs_image: "$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA" }   # component defaults enable_mr_pipelines: true

container_scanning:            # override the template job
  variables:
    CS_IMAGE: "$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA"   # REQUIRED unless using Auto DevOps vars
    CS_DOCKERFILE_PATH: "Dockerfile"
    CS_INCLUDE_LICENSES: "true"   # optional: licenses in CycloneDX
    CS_REPORT_OS_EOL: "true"      # optional: EOL OS detection
```
- Job `container_scanning`, stage `test`, image `registry.gitlab.com/security-products/container-scanning:8`, `GIT_STRATEGY: none`, `dependencies: []`.
- Default `CS_IMAGE` = `$CI_APPLICATION_REPOSITORY:$CI_APPLICATION_TAG` (Auto DevOps vars) → **you must set `CS_IMAGE`**. `CS_REGISTRY_USER/PASSWORD` default to `$CI_REGISTRY_USER/$CI_REGISTRY_PASSWORD` when image is in `$CI_REGISTRY`.
- Reports: `container_scanning: gl-container-scanning-report.json` and `cyclonedx: "**/gl-sbom-*.cdx.json"` (SBOM `gl-sbom-report.cdx.json`).
- Free: JSON + CycloneDX artifacts, advisories-community (time-delayed) DB. **Ultimate**: MR/Security tab, latest advisory DB, auto-remediation, allowlist, dependency list.
- Image must be built **before** `test` stage (build stage) or use `archive://` scanning (`CS_IMAGE: "archive://image.tar"`).
- Grype analyzer is no longer maintained (stops working in 19.0); Trivy only.

### 1.5 IaC scanning (KICS) — covers OpenTofu/Terraform
Source: `doc/user/application_security/iac_scanning/_index.md`, template `Jobs/SAST-IaC.gitlab-ci.yml`.

```yaml
include:
  - template: Jobs/SAST-IaC.gitlab-ci.yml
  # or: - component: gitlab.com/components/sast/iac-sast@3.5.0
```
- Job `kics-iac-sast`, image `kics:6`, report type **`sast`** (`gl-sast-report.json`). Tier Free to run; MR/vuln report = Ultimate. Controlled with `SAST_DISABLED`, `SAST_EXCLUDED_ANALYZERS: kics`, `SAST_EXCLUDED_PATHS`.
- Note: both SAST and IaC jobs write `gl-sast-report.json` — they are separate jobs so no clash.

### 1.6 DAST (optional, Ultimate)
Source: `doc/user/application_security/dast/browser/configuration/enabling_the_analyzer.md`, template `Security/DAST.gitlab-ci.yml` (DAST_VERSION 6 since 18.0).

```yaml
stages: [build, test, deploy, dast]
include:
  - template: Security/DAST.gitlab-ci.yml
dast:
  variables:
    DAST_TARGET_URL: "$STAGING_URL"     # or produce environment_url.txt in an earlier job
  dependencies: []                      # if not using environment_url.txt
```
- Rules require `$GITLAB_FEATURES =~ /\bdast\b/` → silently absent without Ultimate. Needs a `dast` stage. Proxy-based DAST removed in 17.3.

### 1.7 MR pipelines for all scanners
Source: `doc/user/application_security/detect/security_configuration.md` ("Use security scanning tools with merge request pipelines").
```yaml
variables:
  AST_ENABLE_MR_PIPELINES: "true"   # introduced 18.0; recommended
```
Every template has the same 3-block rule: run in MR pipeline if MR exists → `when: never` for branch pipeline when `$CI_OPEN_MERGE_REQUESTS` → else run in branch pipeline (`$CI_COMMIT_BRANCH`). So on `main` after merge they still run in the branch pipeline (needed to populate the vulnerability report on the default branch).

---

## 2. Building images on GitLab.com hosted runners

### 2.1 Kaniko status (verified)
- `github.com/GoogleContainerTools/kaniko` — GitHub API: `archived: true`, last push 2025-06-03. Issue #3348 "State of Kaniko: Unmaintained?".
- GitLab doc `doc/ci/docker/using_kaniko.md` is now titled **"Use kaniko to build Docker images (removed)"**: "kaniko is no longer a maintained project … Use Docker…, Buildah…, Podman… instead."
- Chainguard fork `chainguard-dev/kaniko` is maintained (security patches only, "No major feature work is planned") but **publishes no container images** ("Binary release artifacts such as container images are not published… gcr.io/kaniko-project/executor … unmaintained").
- **Recommendation:** Docker-in-Docker on hosted runners (simplest, matches GitLab's `Docker.gitlab-ci.yml`/`Cosign.gitlab-ci.yml` templates and gives the digest via `docker inspect`). Fallback: BuildKit rootless.

### 2.2 Why dind works on GitLab.com
`doc/ci/runners/hosted_runners/linux.md`: "Runners with any of the `saas-linux-<size>-<architecture>` tags are configured to run in `privileged` mode to support Docker-in-Docker." Untagged jobs run on `saas-linux-small-amd64` (2 vCPU / 8 GB). `saas-linux-medium-amd64` (4 vCPU/16 GB) is available on all tiers; large+ = Premium/Ultimate.

### 2.3 Docker-in-Docker build + push (recommended)
Based on `doc/user/packages/container_registry/build_and_push_images.md` and `lib/gitlab/ci/templates/Docker.gitlab-ci.yml`. Current Docker Hub tags: `29.9.0-cli`, `29.9-dind`, `29-cli` …

```yaml
build-image:
  stage: build
  image: docker:29.9-cli
  services:
    - docker:29.9-dind
  variables:
    DOCKER_TLS_CERTDIR: "/certs"       # TLS dind (supported on GitLab.com instance runners)
    IMAGE_REF: "$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA"
  before_script:
    - echo "$CI_REGISTRY_PASSWORD" | docker login "$CI_REGISTRY" -u "$CI_REGISTRY_USER" --password-stdin
  script:
    - docker build --pull -t "$IMAGE_REF" .
    - docker push "$IMAGE_REF"
    - IMAGE_DIGEST="$(docker inspect --format='{{index .RepoDigests 0}}' "$IMAGE_REF")"   # registry/...@sha256:...
    - echo "IMAGE_DIGEST=$IMAGE_DIGEST" >> build.env
  artifacts:
    reports:
      dotenv: build.env
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
    - if: $CI_COMMIT_TAG
```
- Docs advise: don't build directly to `latest`; tag with `$CI_COMMIT_SHA` / `$CI_COMMIT_REF_SLUG` (never `$CI_COMMIT_REF_NAME`, may contain `/`).
- If the service alias is wrong you get `dial tcp: lookup docker … no such host` (service must be reachable as `docker`).

### 2.4 BuildKit rootless (no Docker daemon)
`doc/ci/docker/using_buildkit.md` (includes "Migrate from Kaniko to BuildKit"). Latest `moby/buildkit` tag: `v0.34.0-rootless`.

```yaml
build-rootless:
  stage: build
  image:
    name: moby/buildkit:v0.34.0-rootless
    entrypoint: [""]                 # REQUIRED, else the job runs the daemon and hangs
  variables:
    BUILDKITD_FLAGS: --oci-worker-no-process-sandbox
  before_script:
    - mkdir -p ~/.docker
    - echo "{\"auths\":{\"$CI_REGISTRY\":{\"username\":\"$CI_REGISTRY_USER\",\"password\":\"$CI_REGISTRY_PASSWORD\"}}}" > ~/.docker/config.json
  script:
    - |
      buildctl-daemonless.sh build \
        --frontend dockerfile.v0 \
        --local context=. \
        --local dockerfile=. \
        --output type=image,name=$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA,push=true \
        --metadata-file metadata.json      # UNVERIFIED flag usage here; contains "containerimage.digest"
```
Doc note: rootless builds still need syscalls for user namespaces; GitLab.com hosted runners permit them (privileged).

### 2.5 Buildah (documented alternative)
```yaml
build-buildah:
  stage: build
  image: quay.io/buildah/stable:v1.43.4
  variables:
    STORAGE_DRIVER: vfs
    BUILDAH_FORMAT: docker
    FQ_IMAGE_NAME: "$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA"
  before_script:
    - echo "$CI_REGISTRY_PASSWORD" | buildah login -u "$CI_REGISTRY_USER" --password-stdin $CI_REGISTRY
  script:
    - buildah build -t $FQ_IMAGE_NAME
    - buildah push $FQ_IMAGE_NAME
```

### 2.6 Cloud Run caveat (GCP side)
Cloud Run deploys directly only from **Artifact Registry**, public Docker Hub, or public GHCR. Other registries (e.g. `registry.gitlab.com`) need an **Artifact Registry remote repository** or a re-push to Artifact Registry (source: docs.cloud.google.com/run/docs/deploying). Plan to push the same digest to both GitLab registry (for scanning/signing/UI) and Artifact Registry, or configure an AR remote repo pointing at registry.gitlab.com.

---

## 3. SBOM (CycloneDX)

Sources: `doc/ci/yaml/artifacts_reports.md` (`artifacts:reports:cyclonedx` – **Tier: Ultimate**), DS SBOM doc ("Bringing your own SBOM"), syft source.

1. **Free from scanners:** DS v2 → `**/gl-sbom-*.cdx.json`; container scanning → `gl-sbom-report.cdx.json`. Both already declared as `cyclonedx` reports by the templates.
2. **syft** (image SBOM, attach to release/attestation):

```yaml
sbom-image:
  stage: test
  image: alpine:3.24
  needs: [build-image]
  variables:
    SYFT_REGISTRY_AUTH_AUTHORITY: "$CI_REGISTRY"
    SYFT_REGISTRY_AUTH_USERNAME: "$CI_REGISTRY_USER"
    SYFT_REGISTRY_AUTH_PASSWORD: "$CI_REGISTRY_PASSWORD"
  script:
    - apk add --no-cache syft              # Alpine 3.24 ships syft 1.42.4 (latest upstream v1.54.1)
    - syft scan "registry:$IMAGE_DIGEST" -o cyclonedx-json@1.6=gl-sbom-image.cdx.json
  artifacts:
    paths: [gl-sbom-image.cdx.json]
    reports:
      cyclonedx: gl-sbom-image.cdx.json    # ingested only on Ultimate; plain artifact otherwise
```
- **Gotcha (verified in syft source `syft/format/internal/cyclonedxutil/versions.go`):** `DefaultVersion = "1.7"`. GitLab accepts CycloneDX **1.4, 1.5, 1.6** → always use `cyclonedx-json@1.6`. `name@version` parsing is in `syft/format/encoders_collection.go` (`GetByString`).
- Registry auth env vars `SYFT_REGISTRY_AUTH_{AUTHORITY,USERNAME,PASSWORD,TOKEN}` verified in `cmd/syft/internal/options/registry.go`.
- `registry:` source scheme for syft = **UNVERIFIED** (plain `syft <image>` also works).
- Third-party SBOM ingestion must also follow the "GitLab CycloneDX property taxonomy" and is "highly subject to change" per docs.
- Alternative image: `anchore/syft:v1.54.1-debug` (debug variant; shell presence UNVERIFIED).

---

## 4. Keyless signing with cosign (Sigstore) using GitLab OIDC

Sources: `doc/ci/yaml/signing_examples.md` (Tier Free/Premium/Ultimate, **GitLab.com only**), `lib/gitlab/ci/templates/Cosign.gitlab-ci.yml`, `doc/user/packages/container_registry/cosign_tutorial.md`, `doc/user/packages/container_registry/_index.md`.

Rules from the doc:
- Cosign `>= 2.0.1`; token must have `aud: sigstore`; cosign reads it from `SIGSTORE_ID_TOKEN` automatically.
- `id_tokens` must be in the project's own `.gitlab-ci.yml` (**not** in included-from-another-project files, child pipelines, Auto DevOps) — epic 11637.
- Build and sign in the **same job**; sign the **digest**.

### 4.1 Sign (in build job)
```yaml
build-and-sign:
  stage: build
  image: docker:29.9-cli
  services: [docker:29.9-dind]
  variables:
    DOCKER_TLS_CERTDIR: "/certs"
    COSIGN_YES: "true"
    IMAGE_REF: "$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA"
  id_tokens:
    SIGSTORE_ID_TOKEN:
      aud: sigstore
  before_script:
    - apk add --no-cache cosign jq          # docker:29.9-cli is alpine 3.24 -> cosign 3.0.6
    - docker login -u "gitlab-ci-token" -p "$CI_JOB_TOKEN" "$CI_REGISTRY"
  script:
    - docker build --pull -t "$IMAGE_REF" .
    - docker push "$IMAGE_REF"
    - IMAGE_DIGEST=$(docker inspect --format='{{index .RepoDigests 0}}' "$IMAGE_REF")
    - |
      cosign sign "$IMAGE_DIGEST" \
        --registry-referrers-mode oci-1-1 \
        --annotations "com.gitlab.ci.pipeline.url=$CI_PIPELINE_URL" \
        --annotations "com.gitlab.ci.commit.sha=$CI_COMMIT_SHA" \
        --annotations "tag=$CI_COMMIT_SHA"
    - echo "IMAGE_DIGEST=$IMAGE_DIGEST" >> build.env
  artifacts:
    reports: { dotenv: build.env }
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH   # sign only trusted refs (identity encodes the ref)
    - if: $CI_COMMIT_TAG
```
(The GitLab tutorial pairs `--registry-referrers-mode oci-1-1` with `COSIGN_EXPERIMENTAL=1` on cosign v2; the registry UI then shows a signature icon per tag.)

### 4.2 Verify
```yaml
verify-image:
  stage: test
  image: alpine:3.24
  needs: [build-and-sign]
  script:
    - apk add --no-cache cosign
    - |
      cosign verify "$IMAGE_DIGEST" \
        --certificate-identity "${CI_PROJECT_URL}//.gitlab-ci.yml@refs/heads/${CI_DEFAULT_BRANCH}" \
        --certificate-oidc-issuer "${CI_SERVER_URL}"
```
- `--certificate-identity` = instance URL + project path + **`//`** + CI config path + `@` + ref (e.g. `https://gitlab.com/grp/riskgate//.gitlab-ci.yml@refs/heads/main`). A single slash causes "none of the expected identities matched".
- Tag signing: `--certificate-identity "${CI_PROJECT_URL}//.gitlab-ci.yml@refs/tags/v1.2.3"`.
- Blob signing: `cosign sign-blob artifact.txt --bundle cosign.bundle`; verify with `cosign verify-blob artifact.txt --bundle cosign.bundle --certificate-identity … --certificate-oidc-issuer https://gitlab.com`. In cosign v3, `--bundle` is **required** for sign-blob.
- SBOM attestation (keyless): `cosign attest --type cyclonedx --predicate gl-sbom-image.cdx.json "$IMAGE_DIGEST"`; verify with `cosign verify-attestation --type cyclonedx …` (flags from cosign docs; GitLab-specific behaviour **UNVERIFIED**).

### 4.3 Version gotcha (cosign v3 vs GitLab registry)
- Cosign v3.0 (Oct 2025) defaults: new protobuf bundle format, signing config from TUF, and "container signatures stored as an OCI Image 1.1 referring artifact" (cosign CHANGELOG). Latest: v3.1.3 / v2.6.5 (2026-08-06).
- GitLab doc: "While the GitLab container registry supports the OCI 1.1 manifest `subject` field, it does **not fully implement the OCI 1.1 Referrers API**."
- `apk add cosign` on Alpine 3.24 (base of `docker:29.9-cli`) installs **cosign 3.0.6**; Alpine 3.22 has 2.4.3.
- **UNVERIFIED** whether cosign v3 default sign+verify round-trips cleanly against registry.gitlab.com. Mitigation: test on day 1; if it fails, pin cosign 2.x (e.g. run sign/verify in `alpine:3.22`, or download the v2.6.5 release binary) and keep `--registry-referrers-mode oci-1-1`. Always sign and verify with the **same major** cosign version.

---

## 5. Environments, deployment tiers, protection, auto-stop

Sources: `doc/ci/environments/_index.md`, `protected_environments.md`, `deployment_approvals.md`, `doc/ci/yaml/_index.md` (`environment:*`), `doc/api/protected_environments.md`, `doc/api/deployments.md`, `doc/ci/resource_groups/_index.md`.

```yaml
deploy-staging:
  stage: deploy
  environment:
    name: staging
    url: $STAGING_URL                # may come from a dotenv report (dynamic URL, see below)
    deployment_tier: staging         # production|staging|testing|development|other (vars allowed since 18.5)
    on_stop: stop-staging            # optional
  resource_group: staging            # serialize deploys
  script: ./deploy.sh staging

deploy-prod:
  stage: deploy
  environment:
    name: production
    deployment_tier: production
    url: https://ledger.example.com
  resource_group: production
  script: ./deploy.sh production

review-app:
  environment:
    name: review/$CI_COMMIT_REF_SLUG
    url: https://$CI_ENVIRONMENT_SLUG.example.com
    on_stop: stop-review
    auto_stop_in: 1 day              # "never", "7 days", "1 hour and 30 minutes" … worker runs hourly
  rules:
    - if: $CI_MERGE_REQUEST_ID

stop-review:
  environment:
    name: review/$CI_COMMIT_REF_SLUG
    action: stop                     # start|prepare|stop|verify|access
  when: manual
  variables: { GIT_STRATEGY: none }
  rules:
    - if: $CI_MERGE_REQUEST_ID
      when: manual
```

Dynamic URL (e.g. Cloud Run revision URL) — documented pattern:
```yaml
deploy-canary:
  script:
    - URL=$(./deploy.sh canary)                         # print URL
    - echo "DYNAMIC_ENVIRONMENT_URL=$URL" >> deploy.env
  artifacts:
    reports:
      dotenv: deploy.env
  environment:
    name: production-canary
    url: $DYNAMIC_ENVIRONMENT_URL
    deployment_tier: production
```

Verification jobs that touch the env without creating a deployment: `environment: { name: production, action: verify }` (also `prepare`, `access`).

Tier auto-guessing by name: `/(dev|review|trunk)/i`→development, `/(test|tst|int|ac(ce|)pt|qa|qc|control|quality)/i`→testing, `/(st(a|)g|mod(e|)l|pre|demo|non)/i`→staging, `/(pr(o|)d|live)/i`→production; tier can't be set in UI; existing envs keep their tier (update via Environments API).

### 5.1 Protected environments + deployment approvals (Premium/Ultimate)
- UI: Settings > CI/CD > Protected environments. API:
```bash
curl --request POST --header "PRIVATE-TOKEN: $TOKEN" --header 'Content-Type: application/json' \
  --data '{"name":"production","deploy_access_levels":[{"access_level":40}],
           "approval_rules":[{"access_level":40,"required_approvals":1}]}' \
  "https://gitlab.com/api/v4/projects/$PROJECT_ID/protected_environments"
```
- Approval: UI (Operate > Environments > deployment status badge) or `POST /projects/:id/deployments/:deployment_id/approval` with `status=approved|rejected`, optional `comment`, `represented_as`.
- By default the pipeline triggerer **cannot self-approve** (setting "Allow pipeline triggerer to approve deployment").
- Doc: "Deployment approval doesn't automatically start the corresponding deployment job. You must manually run the job." (The job itself need not be `when: manual`.)
- Approval rules apply to **every** deployment to that environment → they conflict with "low risk = hands-off to prod" if put on `production`. See §11.4 for the risk-tier pattern.

### 5.2 resource_group process modes
`unordered` (default), `oldest_first`, `newest_first`, `newest_ready_first`; change via `PUT /projects/:id/resource_groups/:key` with `process_mode`. Use `oldest_first` or `newest_ready_first` for prod.

### 5.3 Auto Rollback (Ultimate)
Settings > CI/CD > Automatic deployment rollbacks. Triggered by a **critical alert** whose payload contains `gitlab_environment_name`; GitLab redeploys the most recent successful deployment; max one rollback per 3 minutes; skipped if a deployment is running. Could be wired to the monitoring agent via an alert integration (HTTP endpoint) — alert-endpoint details **UNVERIFIED** for 2026. Alternative: the agent re-runs the previous successful deploy job (`POST /projects/:id/jobs/:job_id/retry`) or calls Cloud Run traffic API directly.

---

## 6. Releases

Sources: `doc/ci/yaml/_index.md#release`, `doc/user/project/releases/release_cli.md`, `release_cicd_examples.md`, glab docs (`docs/source/release/create.md`, `changelog/generate.md`).

- `release:` keyword executes `glab release create` (GA 18.4, fallback to release-cli until 20.0). Authenticates with `CI_JOB_TOKEN` by default; `GITLAB_TOKEN`/`GITLAB_ACCESS_TOKEN`/`OAUTH_TOKEN` in the job override it.
- release-cli: **deprecated in 18.0, removal planned 20.0**.
- If the release already exists the `release` job **fails**. Release is created only if `script` succeeds; `script` is required.

### 6.1 Tag-driven release with notes from file
```yaml
release:
  stage: release
  image: registry.gitlab.com/gitlab-org/cli:latest
  rules:
    - if: $CI_COMMIT_TAG =~ /^v\d+\.\d+\.\d+$/
  script:
    - echo "Releasing $CI_COMMIT_TAG"
  release:
    tag_name: $CI_COMMIT_TAG
    name: "Autonomy Ledger $CI_COMMIT_TAG"
    description: './release-notes.md'      # path relative to $CI_PROJECT_DIR, no spaces
    assets:
      links:
        - name: "Container image (signed)"
          url: "https://$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA"   # display link
          link_type: image
        - name: "SBOM (CycloneDX)"
          url: "$CI_PROJECT_URL/-/jobs/$SBOM_JOB_ID/artifacts/raw/gl-sbom-image.cdx.json"
```

### 6.2 Release from default branch, semver computed in a prior job
```yaml
prepare-release:
  stage: release
  rules:
    - if: $CI_COMMIT_TAG
      when: never
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
  script:
    - echo "TAG=v$(cat VERSION)" >> variables.env     # or compute next semver from risk tier/labels
  artifacts:
    reports: { dotenv: variables.env }

release:
  stage: release
  image: registry.gitlab.com/gitlab-org/cli:latest
  needs: [{ job: prepare-release, artifacts: true }]
  rules:
    - if: $CI_COMMIT_TAG
      when: never
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
  script: [ "echo releasing $TAG" ]
  release:
    tag_name: '$TAG'
    ref: '$CI_COMMIT_SHA'
    description: './release-notes.md'
```
Note: `release_cicd_examples.md` warns that "Release first, tag second" makes the new tag start **another** tag pipeline → guard with `if: $CI_COMMIT_TAG → when: never`.

### 6.3 Using glab directly
```yaml
release-glab:
  image: registry.gitlab.com/gitlab-org/cli:latest
  variables:
    GLAB_ENABLE_CI_AUTOLOGIN: "true"     # sends CI_JOB_TOKEN as JOB-TOKEN header
  script:
    - glab changelog generate --version "${TAG#v}" > release-notes.md   # uses `Changelog:` git trailers; GET /repository/changelog allowed for job token
    - glab release create "$TAG" -F release-notes.md --ref "$CI_COMMIT_SHA" --name "Release $TAG"
```
**Do not** set `GITLAB_TOKEN: $CI_JOB_TOKEN` (sent as PRIVATE-TOKEN → `404`). Other flags: `-N/--notes`, `-F/--notes-file`, `-a/--assets-links` (JSON), `-T/--tag-message`, `-m/--milestone`, `--no-update`, `--use-package-registry`.

---

## 7. Feature flags (Unleash-compatible)

Sources: `doc/operations/feature_flags.md`, `doc/api/feature_flags.md`, `lib/api/unleash.rb` (server), Unleash python SDK (`UnleashClient` 6.9.0 on PyPI, 2026-10-07).

- Credentials: Deploy > Feature flags > **Configure** shows **API URL** (`https://gitlab.com/api/v4/feature_flags/unleash/<project_id>`), **Instance ID** (token), **Application name** = **the environment name** (e.g. `staging`, `production`), used for environment-scope evaluation.
- Server side (`lib/api/unleash.rb`): endpoints `GET …/client/features` (and deprecated `…/features`), `POST …/client/register` and `…/client/metrics` are accepted but "not supported yet" (return 200). Auth: header `UNLEASH-INSTANCEID` (or `instance_id` param); app name: header `UNLEASH-APPNAME` (or `app_name`). No streaming endpoint.
- Strategies: `default` (All users), `flexibleRollout` (Percent rollout), `gradualRolloutUserId` (Percent of users), `userWithId`, `gitlabUserList`.
- Limits on GitLab.com: Free 50 / Premium 150 / Ultimate 200 flags per project. Unauthenticated rate limit per source IP (≈ 500 clients at 1 req/min).
- Unleash Proxy deprecated upstream (EOL 2026-11-26); **Unleash Edge is NOT compatible with GitLab**.

Python (FastAPI) client — the SDK sends `unleash-appname` and `unleash-instanceid` headers (verified in `UnleashClient/_headers.py`):
```python
from UnleashClient import UnleashClient
import os

ff = UnleashClient(
    url=os.environ["UNLEASH_URL"],              # https://gitlab.com/api/v4/feature_flags/unleash/<project_id>
    app_name=os.environ["UNLEASH_APP_NAME"],    # = GitLab environment name: "staging" / "production"
    instance_id=os.environ["UNLEASH_INSTANCE_ID"],
    refresh_interval=15,
    disable_metrics=True,                        # GitLab ignores metrics/register anyway
    disable_registration=True,
)
ff.initialize_client()

def flag(name: str, user_id: str | None = None) -> bool:
    ctx = {"userId": user_id} if user_id else {}
    return ff.is_enabled(name, ctx)
```
- Python SDK v6 uses a new evaluation engine; compatibility with GitLab's pre-v4 Unleash API is **UNVERIFIED** — test early; if it misbehaves, pin `UnleashClient<6` (UNVERIFIED version cutoff) or call `GET …/client/features` yourself.
- Do **not** pass the Instance ID as `custom_headers={'Authorization': …}` (that's for Unleash's own server); use `instance_id`.
- Toggle via API (Developer+ token; **not** CI_JOB_TOKEN):
```bash
curl --request PUT --header "PRIVATE-TOKEN: $TOKEN" --header "Content-Type: application/json" \
  --data '{"active": false}' "https://gitlab.com/api/v4/projects/$PROJECT_ID/feature_flags/new_ledger_view"
```
Create with environment scope: `{"name":"x","version":"new_version_flag","strategies":[{"name":"default","parameters":{},"scopes":[{"environment_scope":"production"}]}]}` (`version` deprecated but still shown in docs).

---

## 8. Auto-merge

Sources: `doc/api/merge_requests.md`, `doc/user/project/merge_requests/auto_merge.md`, glab `mr/merge.md`.

```bash
# set auto-merge (merges when all merge checks pass)
curl --request PUT --header "PRIVATE-TOKEN: $TOKEN" \
  --data "auto_merge=true" --data "sha=$HEAD_SHA" \
  --data "should_remove_source_branch=true" --data "squash=true" \
  "https://gitlab.com/api/v4/projects/$PROJECT_ID/merge_requests/$MR_IID/merge"

# cancel (new in 19.5; also removes from merge train)
curl --request POST --header "PRIVATE-TOKEN: $TOKEN" \
  "https://gitlab.com/api/v4/projects/$PROJECT_ID/merge_requests/$MR_IID/cancel_auto_merge"
```
- Attributes: `auto_merge` (bool), `merge_commit_message`, `merge_when_pipeline_succeeds` (**deprecated 17.11**, use `auto_merge`), `sha` (must equal source HEAD; required if group setting "require a commit SHA on the merge requests API" — 19.2), `should_remove_source_branch`, `squash`, `squash_commit_message`.
- Errors: `400 SHA must be provided`, `401` no permission, `405` cannot merge, `409 SHA does not match HEAD`, `422 Branch cannot be merged`.
- Old cancel endpoint `POST …/cancel_merge_when_pipeline_succeeds` is deprecated.
- With merge trains enabled, `auto_merge` adds the MR to the train (19.1).
- glab: `glab mr merge <iid> --auto-merge --sha <sha> --squash --remove-source-branch --yes` (`--auto-merge` defaults **true**).
- Push option: `git push -o merge_request.create -o merge_request.merge_when_pipeline_succeeds` (push-option name still the MWPS form).
- Merge checks enforced by auto-merge: required approvals, no blocking MRs, no conflicts, **successful pipeline (always required for auto-merge)**, resolved threads, not Draft, external status checks passed, no denied policies, all pipelines green when SEP/PEP exist, title pattern, "Merge after" date.
- **Gotchas:** "If you add new commits to the merge request, GitLab cancels the request" (an agent pushing a fix after scoring must re-set auto-merge). Commenting after setting auto-merge blocks until threads resolved (if "all threads must be resolved" is on). Requires Developer+ (and branch-protection merge rights).
- `CI_JOB_TOKEN` cannot call the merge endpoint (only `GET` MR endpoints) → use a project/group access token, service-account PAT, or the Duo flow's token (whether the flow `GITLAB_TOKEN` with `ai_workflows` scope may call this endpoint is **UNVERIFIED** here).

---

## 9. GitLab-managed OpenTofu/Terraform state

Sources: `doc/user/infrastructure/iac/_index.md`, `terraform_state.md`, `gitlab.com/components/opentofu` README + `templates/validate-plan-apply.yml` (latest tag **4.9.0**, 2026-08-31; default `opentofu_version: '1.12.6'`).

- GitLab **no longer distributes Terraform CI templates or `terraform-images`**; use the OpenTofu component (or self-host templates). `lib/gitlab/ci/templates/Terraform/` now only has `Module-Base.gitlab-ci.yml`; `OpenTofu.latest.gitlab-ci.yml` is a port of the component (for self-managed).
- Tier: Free+. On GitLab.com no admin setup needed.

```hcl
# infra/backend.tf  (or set input auto_define_backend: true)
terraform {
  backend "http" {}
}
```
```yaml
include:
  - component: $CI_SERVER_FQDN/components/opentofu/validate-plan-apply@4.9.0
    inputs:
      version: 4.9.0                 # component version (used to pick the job image)
      opentofu_version: 1.12.6
      root_dir: infra/
      state_name: production         # -> /api/v4/projects/:id/terraform/state/production
      auto_define_backend: true
      apply_save_outputs_as_dotenv: true
      apply_output_dotenv_prefix: 'TOFU_'
      # post_mr_plan_comment: true   # needs GITLAB_TOFU_MR_PLAN_TOKEN? (UNVERIFIED which token)
      # apply_rules: [{ if: '$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH' }]   # default is when: manual on default branch
      # enable_id_tokens: true       # then define .gitlab-tofu:id_tokens with id_tokens (e.g. GCP WIF)
stages: [validate, build, deploy]    # component defaults: stage_validate/stage_build/stage_deploy
```
- Job names: `fmt`, `validate`, `plan`, `apply` (`full-pipeline` adds `test`, destroy jobs). Other templates: `fmt`, `validate`, `plan`, `apply`, `destroy`, `detect-drift`, `delete-state`, `job-templates` (hidden `.opentofu:*` jobs to `extends`), `module-release`, `policy-enforcement` (OPA, experimental).
- Default `plan_rules`: MR pipelines, parent_pipeline, or branch pipeline when no MR. Default `apply_rules`: `if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH` + `when: manual`.
- `gitlab-tofu` env vars: `TF_HTTP_USERNAME` (default `gitlab-ci-token`), `TF_HTTP_PASSWORD` (default `$CI_JOB_TOKEN`), `TF_HTTP_ADDRESS` (default `$CI_API_V4_URL/projects/$CI_PROJECT_ID/terraform/state/<state>`), `TF_HTTP_LOCK_ADDRESS` (`$TF_HTTP_ADDRESS/lock`), `TF_HTTP_LOCK_METHOD` (`POST`), `TF_HTTP_UNLOCK_METHOD`, `TF_HTTP_RETRY_WAIT_MIN` (5); `GITLAB_TOFU_STATE_NAME`, `GITLAB_TOFU_ALLOW_DEVELOPER_ROLE` (adds `-lock=false` to plan), `GITLAB_TOFU_AUTO_ENCRYPTION(_PASSPHRASE)`, `GITLAB_TOFU_HOOKS_DIR` (`.gitlab/ci/hooks/pre-plan.sh` …).
- **Permissions:** lock/unlock/write (`apply`) needs **Maintainer/Owner**; read via `plan -lock=false` needs Developer+. The job token inherits the role of the pipeline triggerer → if a bot/service account triggers main-branch pipelines it must be Maintainer for auto-apply.
- Plan files are **unencrypted** and may hold secrets; component default `plan_artifacts_access: 'none'`. Important because the hackathon repo must be **public** (pipeline/job logs visible).
- Manual backend config (local dev): `glab opentofu init <state>` (glab ≥ 1.66) or
```bash
TF_ADDRESS="https://gitlab.com/api/v4/projects/${PROJECT_ID}/terraform/state/${STATE}"
tofu init -backend-config=address=${TF_ADDRESS} -backend-config=lock_address=${TF_ADDRESS}/lock \
  -backend-config=unlock_address=${TF_ADDRESS}/lock -backend-config=username=${TF_USERNAME} \
  -backend-config=password=${TF_PASSWORD} -backend-config=lock_method=POST \
  -backend-config=unlock_method=DELETE -backend-config=retry_wait_min=5
```
- Prefer env vars over `-backend-config` in CI (config gets cached into the plan → lock failures on apply).
- MR widget: `artifacts:reports:terraform` (tfplan JSON) shows OpenTofu plan summary in the MR.

### 9.1 GCP auth from CI (for tofu + Cloud Run deploy) — `doc/ci/cloud_services/google_cloud/_index.md`
```yaml
.gcp-auth:
  id_tokens:
    GITLAB_OIDC_TOKEN:
      aud: https://gitlab.com          # must match the WIF provider's allowed audience
  before_script:
    - |
      PAYLOAD=$(cat <<EOF
      {"audience":"//iam.googleapis.com/projects/${GCP_PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/providers/${PROVIDER_ID}",
       "grantType":"urn:ietf:params:oauth:grant-type:token-exchange",
       "requestedTokenType":"urn:ietf:params:oauth:token-type:access_token",
       "scope":"https://www.googleapis.com/auth/cloud-platform",
       "subjectTokenType":"urn:ietf:params:oauth:token-type:jwt",
       "subjectToken":"${GITLAB_OIDC_TOKEN}"}
      EOF
      )
    - FEDERATED_TOKEN=$(curl --fail -s https://sts.googleapis.com/v1/token -H "Content-Type: application/json" -d "$PAYLOAD" | jq -r .access_token)
    - |
      export CLOUDSDK_AUTH_ACCESS_TOKEN=$(curl --fail -s \
        "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${GCP_SA_EMAIL}:generateAccessToken" \
        -H "Authorization: Bearer ${FEDERATED_TOKEN}" -H "Content-Type: application/json" \
        -d '{"scope":["https://www.googleapis.com/auth/cloud-platform"]}' | jq -r .accessToken)
```
- WIF provider: issuer `https://gitlab.com/` (trailing slash), allowed audience `https://gitlab.com` (no slash). GCP **requires** an attribute condition limiting to your group on gitlab.com, e.g. `assertion.namespace_id=='<GROUP_ID>'` (GCP doc), optionally `&& assertion.environment=='production'`.
- ID token claims available for conditions: `sub` (`project_path:{group}/{project}:ref_type:{type}:ref:{branch}`), `namespace_id`, `project_id`, `ref`, `ref_protected`, `environment`, `environment_protected`, `deployment_tier`, `pipeline_source`, `ci_config_ref_uri`, `job_source`, `runner_environment` (`gitlab-hosted`).
- `identity: google_cloud` keyword (Google Cloud IAM integration) exists but is **Beta, GitLab.com only**; the Google `deploy-cloud-run` component (`gitlab.com/google-gitlab-components/cloud-run`) is **archived** — don't use.

---

## 10. Security policies & compliance frameworks

Sources: `doc/user/application_security/policies/{_index,scan_execution_policies,merge_request_approval_policies,pipeline_execution_policies}.md`, `doc/user/compliance/compliance_frameworks/_index.md`, `doc/user/project/merge_requests/status_checks.md`, `doc/api/status_checks.md`.

**All security policy types = Ultimate.** Policies live in a separate **security policy project** at `.gitlab/security-policies/policy.yml`, linked to the group/project (Secure > Policies). **GitLab only syncs policy changes when an MR is merged into the policy project** — direct pushes to `policy.yml` are NOT applied.

### 10.1 Scan execution policy (SEP)
```yaml
scan_execution_policy:
- name: Enforce scanners on default branch and MRs
  description: SAST, secrets, dependency and container scanning on every pipeline
  enabled: true
  rules:
  - type: pipeline
    branches: [main]
  - type: pipeline             # (branch_type: all / target branches also possible)
    branches: ['*']
  actions:
  - scan: secret_detection
  - scan: sast
  - scan: sast_iac
  - scan: dependency_scanning
  - scan: container_scanning
    variables:
      CS_IMAGE: "$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA"
```
(`scan:` values beyond the doc example — `sast_iac`, `dependency_scanning` — are from the schema list; exact enum **UNVERIFIED** in this pass.) Rule types: `pipeline`, `schedule` (`cadence` cron). Duplicate scans happen if `.gitlab-ci.yml` also includes the templates.

### 10.2 Merge request approval policy (MRAP)
```yaml
approval_policy:
- name: Block critical/high new vulns
  enabled: true
  rules:
  - type: scan_finding
    branch_type: default
    scanners: [sast, secret_detection, dependency_scanning, container_scanning]
    vulnerabilities_allowed: 0
    severity_levels: [critical, high]
    vulnerability_states: []        # [] = newly detected
  actions:
  - type: require_approval
    approvals_required: 1
    role_approvers: [maintainer]
  - type: send_bot_message
    enabled: true
  approval_settings:
    prevent_approval_by_author: true
    remove_approvals_with_new_commit: true
  bypass_settings:                  # trusted automations (18.3+)
    service_accounts:
      - id: 12345                   # e.g. the RiskGate/Duo service account
```
Rule types: `scan_finding`, `license_finding`, `any_merge_request` (`commits: any|unsigned`). `enforcement_type: warn` = warn mode (bot comment, bypassable). `fallback_behavior`, `policy_tuning.unblock_rules_using_execution_policies`, `security_report_time_window`.

### 10.3 Pipeline execution policy (PEP)
```yaml
pipeline_execution_policy:
- name: RiskGate mandatory gate
  description: Injects the risk-gate job into every pipeline
  enabled: true
  pipeline_config_strategy: inject_policy      # or override_project_ci (inject_ci deprecated)
  content:
    include:
    - project: my-group/riskgate-policies
      file: policy-ci.yml
      ref: main
  skip_ci:
    allowed: false
  policy_scope:
    projects:
      including:
      - id: 361
```
- Max 5 PEPs per policy project. Reserved stages `.pipeline-policy-pre` / `.pipeline-policy-post`; since 19.0 a failing `.pipeline-policy-pre` job **skips all later jobs**. Policies are enforced on all branches/sources (but project `workflow:rules` can still prevent MR-pipeline jobs). Users triggering pipelines need read access to the policy CI file (or enable "Pipeline execution policies" access setting on the policy project).
- PEP variables override project vars by default (`variables_override` to allow). For DS v2 in a PEP, set `AST_ENABLE_MR_PIPELINES` inside the policy CI file.
- PEP + `id_tokens`: the ID token gets `job_config` (policy URL/sha) and `job_source` claims (18.9). Note cosign doc: `id_tokens` must be in the project's own config for signing — so **don't put the cosign signing job in a PEP**.

### 10.4 Compliance frameworks
- Framework **labels: Premium+**; enforcing compliance pipelines/security policies via frameworks, **requirements & controls** (GitLab controls + external controls), templates (19.1) = **Ultimate**. Created on top-level groups (Owner/Security Manager). Up to 20 frameworks per project. `policy_scope` can target `compliance_frameworks: [{id: …}]`.
- External controls: HMAC-signed pings every 12 h; set status via External Controls API; `pending` > 6 h fails.

### 10.5 External status checks (Ultimate) — fits RiskGate well
- Settings > Merge requests > Status checks (+ "Status checks must succeed" to block merge). GitLab POSTs the MR webhook payload to your URL on MR updates/pushes.
- Respond: `POST /projects/:id/merge_requests/:iid/status_check_responses` with `sha` (source HEAD), `external_status_check_id`, `status=passed|failed|pending` (needs Developer+ token). Retry: `POST …/status_checks/:id/retry`.
- **Gotcha:** "Status checks fail if they stay in the pending state for more than two minutes" → LLM review must answer quickly or be re-triggered with `retry`.

---

## 11. Pipeline mechanics

Sources: `doc/ci/yaml/workflow.md`, `doc/ci/yaml/_index.md`, `doc/ci/jobs/job_rules.md`, `doc/ci/variables/dotenv_variables.md`, `doc/ci/pipelines/downstream_pipelines.md`, `doc/ci/variables/predefined_variables.md`.

### 11.1 workflow:rules — MR pipelines + main + tags, no duplicates
```yaml
workflow:
  name: '$CI_PIPELINE_SOURCE $CI_COMMIT_REF_NAME'
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event" && $CI_MERGE_REQUEST_DRAFT == "true"
      when: never                                   # skip draft MRs (CI_MERGE_REQUEST_DRAFT since 17.10)
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH && $CI_OPEN_MERGE_REQUESTS && $CI_PIPELINE_SOURCE == "push"
      when: never                                   # don't block api/trigger/web pipelines
    - if: $CI_COMMIT_TAG
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
    - if: $CI_PIPELINE_SOURCE =~ /^(web|api|schedule|trigger|pipeline|parent_pipeline)$/
```
- `CI_PIPELINE_SOURCE` values: `api, chat, external, external_pull_request_event, merge_request_event, ondemand_dast_scan, ondemand_dast_validation, parent_pipeline, pipeline, push, schedule, security_orchestration_policy, trigger, web, webide`.
- With "Pipelines must succeed" enabled, `workflow:rules` that create **no** pipeline for an MR leave it stuck at "Checking pipeline status".
- In child pipelines `CI_PIPELINE_SOURCE` is always `parent_pipeline`; use `if: $CI_MERGE_REQUEST_ID` to detect an MR parent.
- Useful MR vars: `CI_MERGE_REQUEST_IID`, `CI_MERGE_REQUEST_DIFF_BASE_SHA` (diff the MR locally: `git diff $CI_MERGE_REQUEST_DIFF_BASE_SHA...HEAD` — no API token needed), `CI_MERGE_REQUEST_LABELS`, `CI_MERGE_REQUEST_EVENT_TYPE` (`detached|merged_result|merge_train`).

### 11.2 rules:changes
```yaml
tofu-plan:
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
      changes:
        paths: ["infra/**/*"]
        compare_to: 'refs/heads/main'     # optional; vars allowed (17.2)
```
- MR pipelines compare against target branch; branch pipelines vs previous commit; **always true** for new branches and pipelines without a push event (tags, schedules, web) unless `compare_to`. Max 50 patterns; quote patterns starting with `*`. Don't use `changes` for security-critical jobs (doc advice for PEPs).

### 11.3 needs / artifacts / dotenv
- `needs: []` start immediately; max 50 needs; `needs: [{job: x, artifacts: false}]`; `needs:optional: true` when the needed job may be excluded by rules.
- `artifacts:reports:dotenv: file.env` → variables available to later-stage jobs and jobs that `needs` it (and downstream pipelines via `needs:project`).
- **Limits/format:** no quoting, no multiline values, max file 5 KB; GitLab.com max dotenv variables: Free 50 / Premium 100 / Ultimate 150. Not for secrets (artifact readable). Use a JSON artifact for complex data (e.g. RiskGate score breakdown).
- **Critical:** "You cannot use dotenv variables in `rules` sections." Dotenv precedence is above job/default YAML vars but below project/group/pipeline vars.
- `artifacts:reports:annotations` → attach `external_link` (label/url) to a job page (e.g. link to RiskGate report / Autonomy Ledger entry).
- `artifacts:reports:junit` for pytest (`pytest --junitxml=report.xml`) → MR Test summary.

### 11.4 Risk tier → autonomy in CI (recommended pattern: dynamic child pipeline)
```yaml
risk-gate:
  stage: riskgate
  image: python:3.12-slim
  script:
    - python -m riskgate.score --policy .riskgate/policy.yml --out riskgate.json   # hard signals + LLM
    - python -m riskgate.render --score riskgate.json --out promote.yml           # emits child pipeline YAML
    - echo "RISK_TIER=$(jq -r .tier riskgate.json)" >> riskgate.env               # for scripts/notifications
  artifacts:
    paths: [riskgate.json, promote.yml]
    reports:
      dotenv: riskgate.env
      annotations: riskgate-annotations.json
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH

promote:
  stage: deploy
  needs: [risk-gate]
  trigger:
    include:
      - artifact: promote.yml
        job: risk-gate
    strategy: mirror            # mirror (18.2+) recommended over depend
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
```
Generated `promote.yml` (low tier):
```yaml
deploy-prod:
  stage: deploy
  script: ./deploy.sh production --image "$IMAGE_DIGEST"
  environment: { name: production, deployment_tier: production }
  resource_group: production
  rules:
    - if: $CI_PIPELINE_SOURCE == "parent_pipeline"
```
Medium tier: same job plus `when: manual` + `manual_confirmation: "RiskGate: medium risk (score 0.54). Approve production promotion?"` (protect `production` so only Maintainers can run it). High tier: no deploy job; the MR is not auto-merged (RiskGate adds an MR approval rule via `POST /projects/:id/merge_requests/:iid/approval_rules` — **Premium**, needs `api` token — or relies on an MRAP).
- Notes: in a dynamic child pipeline config you **cannot use CI/CD variables in `include`**; child jobs can read parent `CI_MERGE_REQUEST_*` vars; optional manual jobs don't block `strategy: mirror`, blocking manual jobs (`allow_failure: false`) do.
- Alternative for prod gating with Premium: protected environment approval rules (§5.1), but they apply to *all* prod deployments.
- Alternative: pass typed values with `trigger:include:inputs` (inputs are static YAML, not from dotenv).

### 11.5 resource_group
```yaml
deploy-prod:
  resource_group: production   # one deploy at a time across pipelines; set process_mode=oldest_first via API
```

---

## 12. Tokens: CI_JOB_TOKEN vs access tokens

Source: `doc/ci/jobs/ci_job_token.md`, `doc/user/project/settings/project_access_tokens.md`, `doc/user/project/releases/release_cli.md`.

`CI_JOB_TOKEN` = same role as the user who triggered the pipeline, valid only while the job runs, REST only (**no GraphQL**). Header: `JOB-TOKEN: $CI_JOB_TOKEN`. Allowed resources (complete list from doc, 19.5):

| API | Allowed with CI_JOB_TOKEN |
|---|---|
| Badges | all |
| Branches | `GET /projects/:id/repository/branches` |
| Commits | `GET …/commits/:sha`, `…/commits/:sha/merge_requests`, `…/commits/:sha/refs` |
| Container registry | login as `$CI_REGISTRY_PASSWORD`; Container registry API (own project) |
| Package registry, Terraform module registry, Packages API | yes |
| Secure files | via `glab securefile` |
| **Deployments API, Environments API** | **all endpoints** |
| Files | `GET …/repository/files/:path/raw` |
| Jobs | `GET /job` only |
| Job artifacts | download only |
| Merge requests | `GET …/merge_requests`, `GET …/merge_requests/:iid` only |
| Notes | `GET` MR notes only |
| Pipeline triggers | `POST …/trigger/pipeline` |
| Pipelines | `PUT …/pipelines/:id/metadata` only |
| **Releases, Release links** | **all endpoints** |
| Repositories | `GET …/repository/archive`, `GET …/repository/changelog` |
| Tags | `GET` tags / single tag |
| Terraform state | yes (used by `gitlab-tofu` as `TF_HTTP_PASSWORD`) |
| Git clone | `https://gitlab-ci-token:${CI_JOB_TOKEN}@gitlab.com/<ns>/<proj>` |
| Git push | only if project setting **"Allow Git push requests to the repository"** (GA 18.4); pushes **do not trigger pipelines** |

**Needs a project/group access token, service-account PAT, or PAT (`api` scope):** set auto-merge / merge, create/update MRs, post MR comments/notes, labels, MR approvals and approval rules, external status check responses, feature-flag CRUD, protected-environment config, resource-group `process_mode`, deployment approval (approver must be a human/eligible user anyway), issue/work-item updates, GraphQL.
- On GitLab.com, **project access tokens require Premium or Ultimate**; during a trial only **one** project access token.
- glab in CI: `GLAB_ENABLE_CI_AUTOLOGIN: "true"` for job token; `GITLAB_TOKEN: $ACCESS_TOKEN` for an access token; never `GITLAB_TOKEN=$CI_JOB_TOKEN`.
- `release:` keyword: job token by default; a `GITLAB_TOKEN` variable in the job overrides it.
- Public repo hygiene: mask/protect tokens; job logs and (non-developer-access) artifacts are public.

---

## 13. Bonus findings relevant to the hackathon

- **AI Catalog sync component** `gitlab.com/components/ai-catalog/catalog-sync@0.0.32` (pre-1.0, "active development"): on tag push, validates and syncs `agents/*.yml` and `flows/*.yml` (flow registry v1 `definition:` with `version: v1`, `environment: ambient`, `components`, `prompts`, `routers`, `flow.entry_point`) to the GitLab AI Catalog; input `flow_triggers` default `[mention, assign, assign_reviewer]`; needs `CATALOG_SYNC_TOKEN` (project access token `api` + Maintainer; group Maintainer token to `enable_in_project`). Useful to keep the RiskGate flow as code with visible CI history.
- **SLSA component** `gitlab.com/components/slsa` (`provenance-signer.yml`, `provenance-verifier.yml`, tag 0.1.1) — optional provenance attestation.
- Duo Agent Platform flows executed from the UI run on CI runners (hosted runners on GitLab.com by default; self-managed runners need tag `gitlab--duo`); flow CI config is `agent-config.yml`, separate from `.gitlab-ci.yml` (see `doc/user/duo_agent_platform/flows/execution/_index.md`).

---

## 14. Reference skeleton `.gitlab-ci.yml` for RiskGate / Autonomy Ledger

```yaml
stages: [build, test, riskgate, deploy, verify, release]

workflow:
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH && $CI_OPEN_MERGE_REQUESTS && $CI_PIPELINE_SOURCE == "push"
      when: never
    - if: $CI_COMMIT_TAG
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
    - if: $CI_PIPELINE_SOURCE =~ /^(web|api|schedule|trigger|parent_pipeline)$/

variables:
  AST_ENABLE_MR_PIPELINES: "true"
  APP_IMAGE: "$CI_REGISTRY_IMAGE/app"
  CS_IMAGE: "$CI_REGISTRY_IMAGE/app:$CI_COMMIT_SHA"
  SECRET_DETECTION_HISTORIC_SCAN: "false"

include:
  - template: Jobs/SAST.gitlab-ci.yml
  - template: Jobs/Secret-Detection.gitlab-ci.yml
  - template: Jobs/SAST-IaC.gitlab-ci.yml
  - template: Jobs/Dependency-Scanning.v2.gitlab-ci.yml       # Ultimate
  - template: Jobs/Container-Scanning.gitlab-ci.yml
  - component: $CI_SERVER_FQDN/components/opentofu/validate-plan-apply@4.9.0
    inputs:
      version: 4.9.0
      opentofu_version: 1.12.6
      root_dir: infra/
      state_name: gcp
      auto_define_backend: true
      stage_validate: test
      stage_build: test
      stage_deploy: deploy

unit-tests:
  stage: test
  image: python:3.12-slim
  needs: []
  script:
    - pip install uv && uv sync --frozen
    - uv run pytest --junitxml=report.xml
  artifacts:
    reports: { junit: report.xml }

build-image:
  stage: build
  image: docker:29.9-cli
  services: [docker:29.9-dind]
  variables:
    DOCKER_TLS_CERTDIR: "/certs"
    COSIGN_YES: "true"
  id_tokens:
    SIGSTORE_ID_TOKEN: { aud: sigstore }
  before_script:
    - apk add --no-cache cosign
    - echo "$CI_REGISTRY_PASSWORD" | docker login "$CI_REGISTRY" -u "$CI_REGISTRY_USER" --password-stdin
  script:
    - docker build --pull -t "$APP_IMAGE:$CI_COMMIT_SHA" .
    - docker push "$APP_IMAGE:$CI_COMMIT_SHA"
    - IMAGE_DIGEST="$(docker inspect --format='{{index .RepoDigests 0}}' "$APP_IMAGE:$CI_COMMIT_SHA")"
    - echo "IMAGE_DIGEST=$IMAGE_DIGEST" >> build.env
    - if [ "$CI_COMMIT_BRANCH" = "$CI_DEFAULT_BRANCH" ] || [ -n "$CI_COMMIT_TAG" ]; then cosign sign --registry-referrers-mode oci-1-1 "$IMAGE_DIGEST"; fi
  artifacts:
    reports: { dotenv: build.env }

risk-gate:
  stage: riskgate
  image: python:3.12-slim
  needs: [build-image, unit-tests]
  script:
    - python -m riskgate.score --policy .riskgate/policy.yml --out riskgate.json
    - python -m riskgate.render --score riskgate.json --out promote.yml
  artifacts:
    paths: [riskgate.json, promote.yml]

deploy-staging:
  stage: deploy
  needs: [build-image, risk-gate]
  extends: .gcp-auth                       # §9.1
  environment: { name: staging, deployment_tier: staging, url: $STAGING_URL }
  resource_group: staging
  script: [ "./scripts/deploy.sh staging \"$IMAGE_DIGEST\"" ]
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH

promote:
  stage: verify
  needs: [risk-gate, deploy-staging]
  trigger:
    include:
      - artifact: promote.yml
        job: risk-gate
    strategy: mirror
  rules:
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH

release:
  stage: release
  image: registry.gitlab.com/gitlab-org/cli:latest
  rules:
    - if: $CI_COMMIT_TAG =~ /^v\d+\.\d+\.\d+$/
  script: [ "echo release $CI_COMMIT_TAG" ]
  release:
    tag_name: $CI_COMMIT_TAG
    description: './release-notes.md'
```
(Skeleton only — `deploy.sh` must push/copy the image to Artifact Registry for Cloud Run, §2.6. Cloud Run canary commands such as `gcloud run deploy --no-traffic --tag canary` / `gcloud run services update-traffic --to-revisions REV=10` are from memory — **UNVERIFIED** in this research.)

---

## 15. UNVERIFIED / open items

1. cosign **v3** (Alpine 3.24 → 3.0.6) default OCI-1.1-referrer storage against registry.gitlab.com (GitLab registry lacks full Referrers API). Test; fallback = cosign 2.x.
2. Unleash Python SDK **v6.x** (6.9.0) compatibility with GitLab's pre-v4 Unleash API (expected OK for polling; streaming not supported).
3. Exact `scan:` enum values for SEP beyond the doc example (`sast_iac`, `dependency_scanning`).
4. Whether the Duo flow `GITLAB_TOKEN` (`ai_workflows` scope, composite identity) may call `PUT …/merge` (auto-merge), status-check responses, approval rules, feature flags.
5. Which user a post-auto-merge `main` pipeline runs as (determines `CI_JOB_TOKEN` role → OpenTofu `apply` needs Maintainer; protected-env deploy rights).
6. `buildctl … --metadata-file` usage for digest; `syft scan registry:<ref>` source prefix; `anchore/syft:*-debug` having a shell.
7. Hackathon account tier (Ultimate/Premium trial?) — determines availability of DS, MR security widget, policies, protected envs, project access tokens.
8. GitLab alert HTTP-endpoint integration for Auto Rollback still available/configured the same way in 19.x.
9. `post_mr_plan_comment` token requirements in the OpenTofu component (README mentions `GITLAB_TOFU_MR_PLAN_TOKEN` for fetching MR plans).

---

## 16. Sources (fetched 2026-10-09)

GitLab docs (raw, master — rendered at docs.gitlab.com/<path without .md>):
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/sast/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/secret_detection/pipeline/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/dependency_scanning/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/dependency_scanning/dependency_scanning_sbom/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/container_scanning/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/iac_scanning/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/dast/_index.md and `dast/browser/configuration/enabling_the_analyzer.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/detect/security_configuration.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/docker/using_docker_build.md, `docker_in_docker.md`, `using_kaniko.md`, `using_buildkit.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/runners/hosted_runners/linux.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/packages/container_registry/build_and_push_images.md, `_index.md`, `cosign_tutorial.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/yaml/signing_examples.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/yaml/artifacts_reports.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/yaml/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/yaml/workflow.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/jobs/job_rules.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/variables/dotenv_variables.md, `predefined_variables.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/pipelines/downstream_pipelines.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/resource_groups/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/environments/_index.md, `protected_environments.md`, `deployment_approvals.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/api/protected_environments.md, `doc/api/deployments.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/project/releases/release_cli.md, `release_cicd_examples.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/operations/feature_flags.md, `doc/api/feature_flags.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/lib/api/unleash.rb
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/api/merge_requests.md, `doc/api/merge_request_approvals.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/project/merge_requests/auto_merge.md, `status_checks.md`, `doc/api/status_checks.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/infrastructure/iac/_index.md, `terraform_state.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/cloud_services/google_cloud/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/secrets/id_token_authentication.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/ci/jobs/ci_job_token.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/project/settings/project_access_tokens.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/application_security/policies/_index.md, `scan_execution_policies.md`, `merge_request_approval_policies.md`, `pipeline_execution_policies.md`
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/compliance/compliance_frameworks/_index.md
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/gitlab_com/_index.md (dotenv limits)
- https://gitlab.com/gitlab-org/gitlab/-/raw/master/doc/user/duo_agent_platform/flows/execution/_index.md

GitLab CI templates (raw): `lib/gitlab/ci/templates/Jobs/{SAST,Secret-Detection,Dependency-Scanning.v2,Container-Scanning,SAST-IaC}.gitlab-ci.yml`, `Security/DAST.gitlab-ci.yml`, `Docker.gitlab-ci.yml`, `Cosign.gitlab-ci.yml`, `OpenTofu.latest.gitlab-ci.yml`.

Components: https://gitlab.com/components/opentofu (README, templates/validate-plan-apply.yml, apply.yml; tag 4.9.0), https://gitlab.com/components/container-scanning (5.2.0), https://gitlab.com/components/secret-detection (2.4.0), https://gitlab.com/components/sast (3.5.0), https://gitlab.com/components/dependency-scanning (2.1.1), https://gitlab.com/components/ai-catalog (0.0.32), https://gitlab.com/components/slsa, https://gitlab.com/google-gitlab-components/cloud-run (archived).

glab: https://gitlab.com/gitlab-org/cli/-/raw/main/docs/source/mr/merge.md, `release/create.md`, `changelog/generate.md`, `mr/approve.md`; releases API (v1.122.0).

External: https://github.com/GoogleContainerTools/kaniko (archived) + issue #3348; https://github.com/chainguard-dev/kaniko README; https://github.com/sigstore/cosign CHANGELOG.md, doc/cosign_sign.md, doc/cosign_verify.md, releases; https://github.com/anchore/syft (README, versions.go, encoders_collection.go, options/registry.go); https://github.com/Unleash/unleash-python-sdk (README, `_headers.py`, `constants.py`), https://pypi.org/project/UnleashClient/; https://pkgs.alpinelinux.org (cosign 3.0.6 in v3.24, syft 1.42.4); Docker Hub tags (docker 29.9.0, moby/buildkit v0.34.0); https://docs.cloud.google.com/run/docs/deploying; https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines.
