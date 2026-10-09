# Setup

This guide takes RiskGate from this repository to a running demo in the GitLab Transcend hackathon sandbox. A more detailed Turkish version is in [SETUP_TR.md](SETUP_TR.md).

**What you need:** a GitLab.com account, a Devpost account, `git`, Python 3.12 with [uv](https://docs.astral.sh/uv/) (for local checks) and, for the optional Google Cloud part, Docker Desktop and a Google account with billing.

**Key dates:** the submission deadline is **2026-10-27 13:00 UTC**. Judging runs until 2026-11-14 and winners are announced around 2026-11-16.

## 1. Join the hackathon sandbox

1. Register for the hackathon on Devpost: <https://gitlab-transcend.devpost.com/>.
2. Open <https://contributors.gitlab.com/transcend-hackathon>, sign in with GitLab, click **Get started** on the Transcend card and submit your Devpost username.
3. Wait for approval (about 24 business hours). You then get:
   - a public project `gitlab-ai-hackathon/transcend-october-2026/<your numeric user ID>/showcase`, with an onboarding issue #1;
   - the Developer role plus the custom "Developer + AI" role in your subgroup.
4. Build there, not in a personal namespace: personal namespaces don't have the Duo Agent Platform.
5. Note the numeric **project ID**: on the project's overview page, open the **⋮** menu (top right) and choose **Copy project ID**.

## 2. Create the personal access token

The sandbox gives entrants no project access tokens or service accounts, and a flow's own token cannot merge. RiskGate's CI jobs therefore use your token.

1. Avatar > **Edit profile** > **Access tokens** (Personal access tokens) > **Add new token**.
2. Name: `riskgate-ci`. Expiration date: **2026-11-19** (valid through judging, expired before 2026-11-20). Scope: **`api`** only. If GitLab offers both fine-grained and legacy tokens, use a legacy token: fine-grained permissions for the Flows API were not verified.
3. Click **Create token** and copy it once. You will paste it into a CI variable in section 5.

## 3. Push this repository into the showcase project

1. Set `gitlab.project_path` in `.riskgate/config.yml` to `gitlab-ai-hackathon/transcend-october-2026/<USER_ID>/showcase` and commit the change.
2. Push. The showcase project already has a README commit and force-push is disabled, so merge its history instead of overwriting it:

   ```sh
   git remote add showcase https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/<USER_ID>/showcase.git
   git ls-remote --symref showcase HEAD        # expect: ref: refs/heads/main
   git fetch showcase
   git branch -M main
   git merge showcase/main --allow-unrelated-histories -X ours -m "Merge the provisioned showcase history"
   git push showcase main
   ```

   `-X ours` keeps this repository's README if the two conflict. Git Credential Manager opens a browser to sign in. Alternatively, sign in with your username and a token that has `write_repository`.
3. Check that **LICENSE** shows as MIT in the project overview, and that the first pipeline on `main` starts (**Build > Pipelines**). Write steps are skipped until the variables exist.

## 4. Create the labels

**Manage > Labels > New label**: `riskgate`, `riskgate::hands-off`, `riskgate::supervised`, `riskgate::assisted`, `riskgate::blocked`, `riskgate-revert`, `riskgate-incident`. The `riskgate` label must exist, because the `/label ~riskgate` quick action in the issue template only applies existing labels.

## 5. CI/CD variables

**Settings > CI/CD > Variables > Add variable**. Use type *Variable*, environments *All*, and leave **Expand variable reference** off.

| Key | Value | Visibility | Protect variable | When |
|---|---|---|---|---|
| `RISKGATE_GITLAB_TOKEN` | the PAT from section 2 | **Masked and hidden** | **off** | now |
| `RISKGATE_INCIDENT_FLOW_CONSUMER_ID` | numeric ID from section 6, item 5 | Visible | off | after enabling the incident flow |
| `RISKGATE_GCP_ENABLED` | `true` | Visible | off | after the Google Cloud bootstrap (section 8) |
| `RISKGATE_CHAOS_CANARY_FAULT_RATE` | `0.5` | Visible | off | **only** during demo issue D. Delete it afterwards. |
| `RISKGATE_AGENT_MONITOR` | `on_failure` or `always` | Visible | off | optional: a post-deploy health review with the Duo CLI (uses credits) |
| `RISKGATE_DRY_RUN` | `1` | Visible | off | optional, rehearsals only: no GitLab writes and no Google Cloud calls |

Why the token is **not protected**: protected variables only reach pipelines on protected branches and tags. The gate runs in merge request pipelines on feature branches, so a protected token would be invisible to it, and the gate would skip its labels, report and auto-merge. *Masked and hidden* keeps the value out of job logs and the UI. A hidden variable cannot be revealed later; to change it, delete it and add it again. [SECURITY.md](../SECURITY.md) covers the trade-off.

Optional: in your onboarding issue, ask the GitLab team to turn on "Pipelines must succeed" for the project.

## 6. Create and enable the flows

GitLab reads `.gitlab/duo/agent-config.yml` only from the default branch. It is already on `main` after section 3.

1. Print the bare flow definition and copy it to the clipboard:

   ```sh
   uv run python scripts/duo/export_flow.py flows/riskgate-delivery.yml | pbcopy        # macOS
   uv run python scripts/duo/export_flow.py flows/riskgate-delivery.yml | Set-Clipboard # Windows PowerShell
   ```

   On Linux, print it and copy it by hand. Before pasting, `uv run python scripts/duo/validate_flows.py` checks both flows against GitLab's flow schema and RiskGate's lint rules.
2. **AI > Flows > New flow** (some pages call the menu **Automate**). Use the `name` and `description` from the YAML file, set visibility to **Public**, paste the exported definition, and save. If GitLab rejects it, the message comes from its flow validator. Post the exact error in your onboarding issue.
3. Enable it: **AI > Flows >** *Managed* tab **>** the flow **> Enable**. Choose this project, add the triggers **Work item > Created** and **Mention**, then **Enable**. GitLab creates a service account named like `ai-<flow name>-gitlab-ai-hackathon` and adds it to the project. Its handle is shown with the flow's trigger under **AI > Triggers**.
4. Repeat for `flows/riskgate-incident.yml`, with the **Mention** trigger only. CI starts this flow through the Flows REST API.
5. Find the incident flow's consumer ID in the GraphQL explorer at <https://gitlab.com/-/graphql-explorer>:

   ```graphql
   query {
     aiCatalogConfiguredItems(projectId: "gid://gitlab/Project/<PROJECT_ID>") {
       nodes { id item { name } }
     }
   }
   ```

   Take the number at the end of `gid://gitlab/AiCatalogItemConsumer/<n>` for the incident flow and store it as `RISKGATE_INCIDENT_FLOW_CONSUMER_ID`.

If GitLab will not let you add a *Work item created* trigger, keep only **Mention**. Create the issue, then comment `@<delivery service account> please deliver this issue`. The flow also starts on a mention.

## 7. Create the custom agent

1. **AI > Agents > New agent**: display name `RiskGate Explainer`, the description from `agents/riskgate-explainer.yml`, visibility **Public**. Paste its `system_prompt`, and select every tool listed under `tools:` in **Available tools**. Then **Create agent** and enable it in this project.
2. To use it, open an MR, open the GitLab Duo sidebar, start a new chat, select **RiskGate Explainer** and ask "Why did this MR get its autonomy level?".

## 8. Google Cloud (optional, for the bonus)

1. Create a Google Cloud account. New customers get a $300 free trial: <https://cloud.google.com/free>.
2. Start Docker Desktop. The bootstrap runs inside the `google/cloud-sdk` image and downloads OpenTofu itself, so you install neither locally.
3. Run the bootstrap from the repository root. It needs a Google Cloud project ID of your choice and the numeric GitLab project ID from section 1. Add `--create-project` if the Google Cloud project does not exist yet. On Windows, `scripts\gcp\bootstrap.ps1` wraps the same command, and [infra/README.md](../infra/README.md) documents its parameters. The command, as pinned at the top of `scripts/gcp/bootstrap.sh`:

   ```sh
   docker run --rm -it \
     -v "$PWD":/workspace -w /workspace \
     -v riskgate-gcloud:/root/.config/gcloud \
     -v riskgate-tools:/opt/riskgate \
     google/cloud-sdk:586.0.0-slim \
     bash scripts/gcp/bootstrap.sh --project <gcp-project-id> --gitlab-project-id <gitlab-project-id> --create-project
   ```

   The script then does the following:
   - It prints a sign-in URL. Open it, approve, and paste the code back.
   - It enables the APIs and checks billing. If billing is not linked, it stops with exit code 3 and prints a console link. Link the trial billing account there and run the same command again. Pass the same flags on every run.
   - It creates the state bucket, shows the OpenTofu plan for [`infra/terraform`](../infra/README.md) and asks before it applies.
   - At the end, it prints a YAML block. Paste it over the `gcp`, `services`, `urls` and `oidc` sections of `.riskgate/config.yml`.
4. Commit `.riskgate/config.yml` and push it to `main`, then set `RISKGATE_GCP_ENABLED` to `true` (section 5). Pipeline rules are evaluated before any job can read `config.yml`, so the variable is needed as well.
5. Create a safety budget: **Console > Billing > Budgets & alerts > Create budget**, for example $10 with alerts at 50 %, 90 % and 100 %.
6. Check that `<urls.ledger_production>/health` returns `{"status":"ok"}`.
7. The push in item 4 starts a `main` pipeline that deploys staging and then production. A commit pushed directly has no MR, so its rollout runs as `supervised`: play the `promote` job in the child pipeline yourself.
8. After that first production deploy, **run the bootstrap once more with the same flags**. This moves `riskgate-ops` from the placeholder image onto the RiskGate image, and the incident flow needs it there.
9. Optional extras:
   - The bootstrap generates one `reader` and one `operator` key for the MCP server and stores them in Secret Manager. Its final output prints the `gcloud secrets versions access` command that reads them. Never commit them.
   - Create the feature flag `calibration-panel` under **Deploy > Feature flags**. Its **Configure** button shows the instance ID the Ledger needs (`RISKGATE_UNLEASH_INSTANCE_ID`, together with `RISKGATE_GITLAB_PROJECT_ID`). [infra/README.md](../infra/README.md) explains how to pass them to the Ledger services.

Without Google Cloud, everything up to the release still runs, and the production rollout renders a single `rollout:skipped` job.

## 9. Optional: use the MCP server from your IDE

Copy `.gitlab/duo/mcp.json.example` to `%APPDATA%\GitLab\duo\mcp.json` (Windows) or `~/.gitlab/duo/mcp.json` (Linux and macOS). Fill in the `riskgate-ops` URL and a reader key, then restart the IDE. Don't commit this file: it is git-ignored. In GitLab Duo Agentic Chat (VS Code or JetBrains), ask "Is the production Ledger healthy?".

## 10. Run the demo

Follow [DEMO_SCRIPT.md](DEMO_SCRIPT.md): four issues, one at a time, with the chaos variable set only for issue D. As you go, record the links in [STAGES.md](STAGES.md) and in the README's stage table and "Where to look" table.

Flow runs use GitLab credits. One participant saw "No credits remain" partway through the hackathon, so run the demo early.

## 11. Record and upload the video

Use the recording checklist and the YouTube settings in [DEMO_SCRIPT.md](DEMO_SCRIPT.md). The video must be under 3 minutes, in English, and Public or Unlisted on YouTube.

## 12. Finish the Devpost submission

Start from `docs/hackathon/devpost_submission.md`. Before you paste it, align the text with what this repository actually does:
- The Terraform state is in a GCS bucket. GitLab-managed state is not available in the sandbox.
- There is no security-triage or release-notes agent. Scanner findings feed the gate, and the release notes come from the semantic review.
- The custom agent is `riskgate-explainer`.
- Supervised changes wait at a manual `promote` job. The flow's Human Input step is for plan approval.
- Assisted changes are not auto-merged: a human reviews and merges them.
- There are two flows (delivery and incident), and CI starts the incident flow through the Flows API.
- Feature flags control the Ledger's calibration panel. Changes do not ship dark.

Then fill in the fields:
- [ ] Project name, elevator pitch, the "About" text, built-with tags.
- [ ] Try-it-out links: the GitLab project URL and the Ledger URL.
- [ ] Video demo link (YouTube).
- [ ] Image gallery: `docs/assets/cover.png` and a few screenshots.
- [ ] Path *Start Fresh*, autonomy level *Hands-off*, all nine DevSecOps stages, GitLab project URL, deployed URL, testing instructions.
- [ ] Fill "Challenges", "Accomplishments" and "What we learned" with what really happened.
- [ ] **You** read and tick the three eligibility checkboxes and accept the terms. Nobody else may do this for you.
- [ ] Submit before **2026-10-27 13:00 UTC**.

## 13. Freeze at the deadline

The rules ask for no changes to the repository, video or submission until winners are announced.
- [ ] Turn off every flow trigger under **AI > Triggers**, and deactivate pipeline schedules under **Build > Pipeline schedules**, including any calibration schedule.
- [ ] Don't push. Keep the Cloud Run services running until winners are announced (about 2026-11-16).
- [ ] After the results: revoke the token (**Access tokens > Revoke**) and shut down the Google Cloud project if you no longer need it.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Creating an issue does not start the flow | The `riskgate` label exists and was applied, and the trigger is on under **AI > Triggers**. As a fallback, mention the flow's service account. |
| The gate posts no report and no label | `RISKGATE_GITLAB_TOKEN` is missing or protected. The job log warns that the write steps were skipped. |
| `incident --start-flow` returns 401 | The Flows API needs the PAT. The job token is rejected. |
| The flows cannot reach the Ledger or the MCP server | The group may not let projects extend the sandbox network policy, in which case `allowed_domains` in `agent-config.yml` is ignored. Ask in your onboarding issue. |
| A settings page returns 403 | The Developer + AI role cannot change some project settings. Post the exact error in your onboarding issue: the GitLab team asked for that. |
| "No credits remain" in Duo | Ask in the onboarding issue or the `#transcend-hackathon` Discord channel. Record the demo as early as you can. |
