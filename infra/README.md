# RiskGate on Google Cloud

OpenTofu code in [`terraform/`](terraform/) and a one-command bootstrap in
[`scripts/gcp/`](../scripts/gcp/). You need **Docker** and a **Google account**. gcloud and
OpenTofu run in a container, so you do not install them.

## What gets created

| Resource | Name | Notes |
|---|---|---|
| Cloud Run services | `riskgate-ledger-staging`, `riskgate-ledger`, `riskgate-ops` | Public (`invoker_iam_disabled`); the apps authenticate writes themselves. Probes on `/health`. `riskgate-ops` runs `riskgate-ops serve-mcp` with 1 warm instance. |
| Artifact Registry | `riskgate` (Docker) | Keeps the 10 newest versions of each image; older versions are deleted after 7 days. |
| Firestore | `(default)`, Native mode | Ledger storage, one collection per environment. Free tier. |
| Secret Manager | `riskgate-ops-keys` | `RISKGATE_OPS_KEYS` for riskgate-ops. Seeded with generated keys that never touch the state file. |
| Service accounts | `riskgate-runtime`, `riskgate-ops`, `riskgate-deployer` | Least privilege; see [IAM](#iam). |
| Workload Identity Federation | pool `gitlab`, provider `gitlab-com` | Keyless CI: only protected refs of your GitLab project can deploy. |
| APIs | run, artifactregistry, monitoring, iam, iamcredentials, sts, firestore, secretmanager | |

State lives in `gs://<project>-riskgate-tfstate` (versioned). The hackathon sandbox gives
entrants no GitLab-managed OpenTofu state, so the bootstrap creates this bucket first.

## Set up (about 10 minutes)

1. **Collect the GitLab IDs.** Open your project (`gitlab-ai-hackathon/transcend-october-2026/<user_id>/showcase`).
   The numeric **Project ID** is on the overview page (the ⋮ menu has "Copy project ID"). Optionally,
   take the numeric ID of the `<user_id>` group from its group page too. Use numbers, never paths.
2. **Pick a Google Cloud project ID**, for example `riskgate-demo-2026`. It can be an existing
   project or a new one (`-CreateProject` / `--create-project`).
3. **Run the bootstrap** from the repository root.

   Windows (PowerShell, with Docker Desktop running):

   ```powershell
   .\scripts\gcp\bootstrap.ps1 -ProjectId riskgate-demo-2026 -GitLabProjectId 81234567 -CreateProject
   ```

   Linux, macOS or Git Bash:

   ```bash
   docker run --rm -it \
     -v "$PWD":/workspace -w /workspace \
     -v riskgate-gcloud:/root/.config/gcloud \
     -v riskgate-tools:/opt/riskgate \
     google/cloud-sdk:586.0.0-slim \
     bash scripts/gcp/bootstrap.sh --project riskgate-demo-2026 --gitlab-project-id 81234567 --create-project
   ```

   Add `-GitLabNamespaceId` / `--gitlab-namespace-id <group id>` to pin the group as well.
   The volume `riskgate-gcloud` keeps your login and `riskgate-tools` caches OpenTofu (pinned to
   1.12.6, checksum-verified).
4. **Sign in.** The first run prints a Google URL. Open it, approve, and paste the code back.
5. **Billing.** If the project has no billing account, the script stops (exit code 3) and prints the
   console link. Link one (new accounts get the $300 free trial), then run the same command again.
6. **Review the plan and type `yes`.** The script enables the APIs, creates the state bucket and
   applies.
7. **Copy the printed YAML** over the `gcp`, `services`, `urls` and `oidc` sections of
   `.riskgate/config.yml` and commit it. The same values are also available as outputs
   (`gcp_project_id`, `gcp_project_number`, `gcp_region`, `gcp_artifact_repo`, `gcp_wif_provider`,
   `gcp_deployer_service_account`, `urls_ledger_staging`, `urls_ledger_production`, `urls_ops`, `config_yaml`).
8. **Set the CI/CD variable `RISKGATE_GCP_ENABLED=true`** in GitLab (Settings > CI/CD > Variables).
   Pipeline rules run before any job can read `config.yml`.
9. **After CI's first production deploy, run the bootstrap again.** `riskgate-ops` starts on the
   placeholder image and follows the image of the production Ledger, so the second run moves it onto
   the real image. (Or pin one with `-OpsImage` / `--ops-image`.)

Re-running is always safe. Pass the same flags each time: OpenTofu converges to exactly what you
pass. `-PlanOnly` / `--plan-only` shows the plan without applying anything.

### riskgate-ops keys (for IDE MCP clients)

The generated keys are one `reader` and one `operator` key. Read them yourself; the script never
prints them:

```bash
gcloud secrets versions access latest --secret=riskgate-ops-keys --project=<project>
```

The format is `ide-reader:reader:<key>,ide-operator:operator:<key>`. Put one key in your **user**
`mcp.json` as `Authorization: Bearer <key>`, never in the repository. To rotate, add a new version
with `gcloud secrets versions add riskgate-ops-keys --data-file=-`. Cloud Run resolves `latest` when
an instance starts, so then roll a new revision:
`gcloud run services update riskgate-ops --region us-central1 --revision-suffix keys-$(date +%Y%m%d%H%M)`.

## How CI authenticates

GitLab CI jobs request an ID token and exchange it at Google STS. Nothing long-lived is stored.

- **Issuer** `https://gitlab.com`. **Condition** `assertion.project_id == "<your id>"`, plus
  `assertion.namespace_id` when you pass it. gitlab.com shares one issuer across all customers, so
  the condition is what keeps other projects out. Fork MR pipelines carry the fork's ID and fail.
- **Audience**: use the `wif_audience` output as `id_tokens: <NAME>: aud:`. That is
  `https://iam.googleapis.com/projects/<number>/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com`,
  Google's default and the narrowest choice. Set `wif_allowed_audiences` if your CI uses another one.
- **Binding**: only `principalSet://…/workloadIdentityPools/gitlab/attribute.ref_protected/true` can
  impersonate `riskgate-deployer`. MR pipelines on unprotected branches cannot touch Google Cloud.

### IAM

| Service account | Grants |
|---|---|
| `riskgate-runtime` (Ledger) | `datastore.user`, `monitoring.viewer` |
| `riskgate-ops` | `run.developer` on both Ledger services, `monitoring.viewer`, `run.viewer`, actAs runtime, `secretAccessor` on `riskgate-ops-keys` |
| `riskgate-deployer` (CI) | `run.admin` on the three services, `artifactregistry.writer` on the repo, `monitoring.viewer`, `run.viewer`, actAs runtime and ops |

`run.viewer` is project-wide and read-only. Cloud Run v2 operation polling and revision listing
are not covered by service-level grants.

## Who owns what

OpenTofu owns the service shell and CI owns the revisions. For the Ledger services OpenTofu
ignores the image, traffic, revision names, client metadata and **environment variables**. CI sets
per-revision variables (`RISKGATE_VERSION`, the demo `RISKGATE_FAULT_RATE`), and a re-apply must
not strip them. So the variables below are seeded once, when a service is created:

`RISKGATE_ENV`, `RISKGATE_STORE=firestore`, `RISKGATE_ALLOWED_PROJECT_IDS`, `RISKGATE_OIDC_AUDIENCE`,
`RISKGATE_GCP_PROJECT`, `RISKGATE_GCP_REGION`, `RISKGATE_GITLAB_PROJECT_ID`.

To change one later, run `gcloud run services update <service> --region <region> --update-env-vars KEY=VALUE`
(see [Manual commands](#manual-commands)).

**Feature flag (calibration panel).** `RISKGATE_GITLAB_PROJECT_ID` is already seeded. After you create
the `calibration-panel` flag (Deploy > Feature flags > Configure shows the instance ID), add the
instance ID to both Ledger services. Each update creates a new revision. It serves at once if the
service routes to its latest revision; otherwise the next CI deploy carries the variable along:

```bash
for svc in riskgate-ledger-staging riskgate-ledger; do
  gcloud run services update "$svc" --region us-central1 --update-env-vars RISKGATE_UNLEASH_INSTANCE_ID=<instance id>
done
```

`riskgate-ops` is not rolled out by CI, so OpenTofu keeps managing its image and environment,
including `RISKGATE_LEDGER_URL` and `RISKGATE_MCP_ALLOWED_HOSTS`.

**Hostnames.** Every URL in `config.yml` is the deterministic
`https://<service>-<project number>.<region>.run.app`. OpenTofu can compute it before the services
exist. The MCP server answers 421 to any other `Host`. Cloud Run also serves a legacy
`<service>-<hash>-<region code>.a.run.app` URL, whose hash cannot be known in advance; the
`cloud_run_service_urls` output lists it after the first apply. Use the deterministic URL, or add
the legacy host to `ops_extra_allowed_hosts` in `terraform/terraform.tfvars` and re-run.

## Costs

New Google Cloud accounts get a **$300 credit for 90 days**. Expect RiskGate to use a few dollars
of it.

| Item | Free tier (per month) | RiskGate usage |
|---|---|---|
| Cloud Run, request-based billing in `us-central1` | 180,000 vCPU-s, 360,000 GiB-s, 2M requests | The Ledger services scale to zero: about $0. |
| `riskgate-ops` warm instance | n/a | Idle billing for 1 vCPU / 512 MiB: roughly $10/month before credits. Set `ops_min_instances = 0` to make it free when idle (MCP clients may then hit a cold start). |
| Artifact Registry | 0.5 GB storage | 10 images of about 100 MB each: a few cents. |
| Firestore `(default)` | 1 GiB storage, 50k reads and 20k writes per day | Free. |
| Secret Manager | 6 active versions, 10k accesses | Free. |
| Cloud Storage (state bucket) | 5 GB in `us-central1`, `us-east1`, `us-west1` | Free. |
| Cloud Monitoring reads | First 1M time series | Free. |

Add a budget alert (Billing > Budgets & alerts) as a safety net.

## Teardown

- **Everything, including all billing:** `gcloud projects delete <project>`. You can restore the
  project within 30 days.
- **Only RiskGate, keeping the project:** run the bootstrap with `-Destroy` / `--destroy`. Three
  things are left on purpose: the Firestore database (Ledger history), the state bucket and the
  enabled APIs. The script prints the commands that remove the first two. The WIF pool is
  soft-deleted for 30 days, and a later bootstrap restores and re-adopts it.

Keep the live URLs up until judging ends (around 2026-11-16) if you submit the Google Cloud bonus.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Billing is not enabled` (exit 3) | Link a billing account, then re-run. |
| `Could not create gs://…-riskgate-tfstate` | Bucket names are global. Pass `--state-bucket <unique-name>`, and the same name on every run. |
| `409 … already exists` for Firestore or the WIF pool | Re-run the bootstrap: it imports or undeletes them. |
| Apply fails right after enabling APIs or creating IAM grants | Propagation delay. Re-run; completed steps are kept. |
| `Revision … already exists` when changing a Ledger setting | CI named the current revision, and OpenTofu resends that name. Make the change with `gcloud run services update`, or drop `template[0].revision` from `ignore_changes` for that one apply. |
| MCP client gets HTTP 421 | It uses a hostname that is not allowed. Use `urls.ops` or set `ops_extra_allowed_hosts`. |
| CI `PERMISSION_DENIED` at STS | The job's `aud` is not `wif_audience`, the ref is not protected, or the project ID is wrong. |

## Manual commands

Open a shell in the same container. The volumes keep your login, and after the first bootstrap
OpenTofu is at `/opt/riskgate/tofu-1.12.6/tofu`:

```bash
docker run --rm -it -v "$PWD":/workspace -w /workspace \
  -v riskgate-gcloud:/root/.config/gcloud -v riskgate-tools:/opt/riskgate \
  google/cloud-sdk:586.0.0-slim bash
gcloud run services list --project <project> --region us-central1
```

## Checks

`infra:validate` in CI runs `fmt -check` and `validate`. The offline tests use mocked providers
for OpenTofu and stub commands for the script, so they need no credentials:

```bash
docker run --rm --entrypoint sh -v "$PWD/infra/terraform":/w -w /w ghcr.io/opentofu/opentofu:1.12.6 \
  -c 'tofu fmt -check -recursive && tofu init -backend=false -input=false >/dev/null && tofu validate && tofu test'
docker run --rm -v "$PWD":/workspace -w /workspace google/cloud-sdk:586.0.0-slim \
  bash scripts/gcp/tests/test_bootstrap.sh
```
