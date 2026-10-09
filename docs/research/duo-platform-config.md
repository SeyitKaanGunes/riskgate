# GitLab Duo Agent Platform: project configuration (everything except flow YAML syntax)

Research date: 2026-10-09. GitLab `master` reports `VERSION` = `19.5.0-pre`, so GitLab.com runs 19.5-era code.
Every doc below was pulled from the GitLab docs source (`gitlab-org/gitlab` `doc/` on `master`, the same Markdown that
renders on docs.gitlab.com), plus a few source files. Last-commit dates for the key pages:
`flows/execution/_index.md` 2026-10-08, `agent-config-yaml.md` 2026-10-08, `mcp_clients.md` 2026-10-09,
`ai_catalog_mcp_servers.md` 2026-08-04, `tool-governance.md` 2026-10-06, `ai_catalog.md` 2026-10-07,
`agents/external.md` 2026-10-08, `triggers/_index.md` 2026-10-01, `api/duo_agent_platform_flows.md` 2026-10-06,
`gitlab_duo_cli/use.md` 2026-10-09.

Anything I could not confirm from a primary source is marked **UNVERIFIED**.
Anything I took from GitLab source code rather than from the docs is marked **[source]**.

---

## 0. Findings that change the RiskGate design

1. **Flows cannot merge MRs, approve MRs, or write releases, environments, or feature flags through their own token.**
   - The flow `GITLAB_TOKEN` is an OAuth token limited to the `ai_workflows` and `mcp` scopes.
   - [source] In `lib/api/merge_requests.rb`, `ai_workflows` is allowed only for GET/HEAD and two write routes:
     - `PUT /projects/:id/merge_requests/:iid` (update)
     - `POST /projects/:id/merge_requests` (create)
   - `PUT .../merge_requests/:iid/merge` does **not** match those patterns, so it is not allowed.
   - `merge_request_approvals.rb`, `environments.rb` and `feature_flags.rb` have no `ai_workflows` access at all.
   - `releases.rb`, `deployments.rb`, `ci/pipelines.rb`, `ci/jobs.rb`, `tags.rb` and `labels.rb` allow GET only.
   - `branches.rb` allows GET and POST. `notes.rb` allows GET and POST. `commits.rb` uses `allow_ai_workflows_access`.
   - **Consequence:** auto-merge, production promotion, GitLab Releases and feature-flag toggles have to run in normal
     CI/CD jobs (with a project access token or a human PAT), not inside a Duo flow. A flow can *decide* and *label*
     the MR, for example add a `riskgate::low` label or reviewers through `update_merge_request`. CI then acts on it.
2. **A flow cannot trigger another flow, and bots cannot trigger flows.**
   - The triggers doc says: "All trigger event types require a human user to perform the triggering action ...
     a flow cannot trigger another flow".
   - [source] A flag `allow_flow_originated_cloud_event_triggers` (19.5, `default_enabled: false`) would lift this.
     It is off.
   - Chaining an issue through the Developer flow, then an MR, then the RiskGate flow will not happen automatically.
     Plan for one of these:
     - (a) a human action, such as marking the MR ready or assigning the RiskGate service account as reviewer;
     - (b) a regular CI job in the MR pipeline that does the scoring;
     - (c) a CI job that starts the flow through the **Flows REST API** with a human PAT (see §9).
3. **Custom flows have no external MCP.**
   - The flow schema (`flow_v2.json`) has no MCP keys.
   - Server-side external MCP exists only for **custom agents** through "MCP servers in the AI Catalog". That feature is
     an **experiment** behind flag `ai_catalog_mcp_servers` (default off; rollout issue labelled "rolling out").
   - On GitLab.com it is limited to **vetted servers**: Linear, Atlassian, Context7. "Arbitrary URLs are not allowed".
   - **Consequence:** a Google Cloud Monitoring MCP server can only be connected through an **MCP client**: the IDE, or
     the **GitLab Duo CLI** (`duo run` headless) configured by `.gitlab/duo/mcp.json` or `~/.gitlab/duo/mcp.json`.
     The CLI is documented to work in CI ("Headless mode: Enables non-interactive use in runners").
   - This is the cleanest documented way to meet the hackathon's "MCP clients" requirement. The monitoring agent becomes
     a CI job that runs `duo run --goal ...` with an MCP config that points at a stdio GCP-monitoring MCP server.
4. **Flow jobs do not receive custom CI/CD variables.**
   - Project, group and instance variables, masked or not, are filtered out of flow jobs.
   - Secrets for a flow must come from **ID tokens** (`id_tokens:` in `agent-config.yml`, GitLab 19.2+) through OIDC
     federation, for example GCP Workload Identity Federation.
   - The egress allowlist must name the GCP endpoints, because the sandbox blocks everything else.
5. **`agent-config.yml` is read only from the default branch.** An MR that changes it has no effect until it is merged.
6. **Triggered flows bill the service account, and service accounts get no included credits.**
   - Credits come from the namespace's monthly commitment pool or on-demand credits.
   - A trial or included-credits-only namespace may fail to run trigger-based flows. **UNVERIFIED** in practice.
   - Confirm that the hackathon sandbox group has pool or on-demand credits.
7. **GitLab is building the same idea.**
   - There is a foundational flow **"Risk Assessment"** (`risk_classification/v1`, AI Catalog item 1014087, created
     2026-08-18). Its description: "Assess the risk of a merge request so review effort can be routed to the changes
     that warrant it."
   - It has flags `duo_mr_risk_classification` (wip, 19.3, off) and `show_duo_mr_risk_classification_widget`
     (beta, 19.5, off).
   - Its design: deterministic diff fetch, then an LLM that answers one true/false claim per "risk domain" with
     evidence and never a score, then `submit_merge_request_risk_classification`. Rails computes the score from
     domain severities.
   - This validates the RiskGate concept and is a useful pattern (LLM gives evidence, deterministic code gives the
     score). It is not usable by us: the flag is off and the submit tool is internal.

---

## 1. Prerequisites

### 1.1 Tier and offering

| Item | Tier (per docs) | Notes |
|---|---|---|
| Duo Agent Platform overall | Premium, Ultimate. Free with purchased GitLab Credits on GitLab.com since 18.10 | GA in 18.8 |
| Custom agents, custom flows, Agentic Chat, foundational Developer, Code Review and Fix CI/CD Pipeline flows | Free (credits), Premium, Ultimate | |
| Triggers | Premium, Ultimate | page header |
| External agents (Claude Code, Codex and others) | Premium, Ultimate | Flag note: "enabled for verified customers ... contact GitLab support" |
| MCP clients (IDE and CLI) | Free (credits), Premium, Ultimate | |
| External MCP servers in the AI Catalog | Premium, Ultimate in the index table; the page says Free, Premium, Ultimate. **Experiment** | flag `ai_catalog_mcp_servers` |
| Agent tool governance | Premium, Ultimate on its own page (the index table also lists Free). **Beta** | |
| SAST FP detection, SAST vulnerability resolution, Secret FP detection, Security Analyst agent | Ultimate | |
| Security Review Flow | Ultimate, beta | |
| GitLab Duo CLI | Premium, Ultimate. GA as CLI 9.0.0 in 19.2 | |

- **Trial:** "If you're on the Free tier and you start an Ultimate trial, your trial includes 24 GitLab credits per user."
- Some frontier models are excluded from trials.
- Without a default Duo namespace, a trial cannot use proxy endpoints, which affects external agents.

### 1.2 Project and namespace requirements

- The project must be in a **group namespace**. Duo settings live on the **top-level group**, which requires the Owner
  role.
- Use Developer, Maintainer or Owner for using flows. Use Maintainer or Owner to enable agents and flows and to create
  triggers.
- The repository needs at least one commit. Otherwise you get "Your request was valid but Workflow failed to complete it".
- If you belong to several Duo namespaces, set a **default GitLab Duo namespace** under Preferences.
- If group membership lock is on, foundational flows fail silently because the service account cannot be added.

### 1.3 GitLab.com top-level group settings

Path: Group > **Settings > GitLab Duo > Change configuration**. Each setting below is a checkbox or dropdown.

| Setting (UI label) | Why we need it |
|---|---|
| **GitLab Duo availability**: On by default or **Always on** (19.1+) | Base switch |
| **GitLab Duo Agent Platform**: "Turn on GitLab Duo Agentic Chat, agents, and flows" | Required (on by default) |
| **Feature preview**: "Turn on experiment and beta GitLab Duo features" | Needed for beta and experiment items (AI Catalog MCP servers, tool governance and others) |
| **Flow execution**: "Allow flow execution" and "Allow foundational flows", plus a checkbox per foundational flow (Code Review, Developer, Fix CI/CD Pipeline, ...) | Required for any flow in the UI or CI |
| **Custom and external agents and flows**: "Allow custom agents", "Allow external agents", "Allow custom flows" (19.0+) | All on by default |
| **External MCP tools**: "Allow external MCP tools" | Required for MCP in IDE and CLI |
| **Data and privacy > Network access**: "Include recommended domains in the allowlist", "Allow all Unix sockets", "**Allow projects to extend network sandbox settings**", plus Allowed and Blocked domain lists | If "Allow projects to extend" is **off** (strict mode), `allowed_domains` in a project's `agent-config.yml` is **ignored**. Turn it on, or add our GCP domains here |
| **Data and privacy > AI Catalog**: "Confine the AI Catalog to this group" (19.0+) | Optional hardening |
| **Tool approval for session** dropdown | Chat and IDE only |
| **Auto mode** dropdown (CLI, 19.5 beta, GitLab.com) | Optional |
| **Model selection > Manage models** | Choose models per feature, including "Agentic Code Review" |
| **GitLab Duo features > Customize code review**: pick a project | Group-level `mr-review-instructions.yaml` and exclusion rules |

### 1.4 Project settings

| Location | Settings |
|---|---|
| Settings > General > **GitLab Duo** | Toggles: "GitLab Duo", "Allow flow execution", "Allow foundational flows". Rows: "**Agent configuration file**" with a **Generate** button that opens an MR adding `agent-config.yml` (19.5, flag `duo_agent_readiness_settings`, on), and "**CI/CD runner**" with a **Check again** button that verifies tag, executor and scope. "Auto mode" toggle. |
| Settings > GitLab Duo > **Change governance** | Tool governance per project, and the MCP Registry tab for blocking MCP servers |
| Settings > Merge requests > **GitLab Duo Code Review** | "Enable automatic reviews by GitLab Duo", "Start a new review on push" (19.5), "GitLab Duo can approve and request changes" (19.5, flag `duo_code_review_decisions`, off by default) |
| Settings > Repository > **Push rules** (only if push rules are used) | Allow the service-account email in "Commit author's email", and branch names `^duo/(fix\|feature\|refactor\|docs)/.*` |
| Left sidebar **AI** menu | **AI > Agents**, **AI > Flows**, **AI > Triggers**, **AI > Sessions**, **AI > MCP servers** (project and group). Group also has **AI > Governance** |

### 1.5 Where "ambient" flows run (runners)

- "Flows executed from the GitLab UI use CI/CD. Flows executed in an IDE run locally."
- Each run creates an ephemeral **workload pipeline**. The runner downloads the **GitLab Duo CLI binary**, which has been
  precompiled since 19.4 (no Node required). The CLI connects over WebSocket to the Duo Workflow Service and executes
  tools.
- **On GitLab.com, hosted runners are used by default** and "meet all of the requirements by default".
  - Exception: if the top-level group has IP address restrictions, hosted runners cannot be used.
  - Running out of compute minutes also blocks flows.
- **Own runner requirements:**
  - Instance runner, or group runner on the **top-level** group. Subgroup and project runners drop the job because of
    the `duo_runner_restrictions` ops flag, which is on.
  - Tag **`gitlab--duo`**. Without it, "jobs ... remain queued indefinitely".
  - Docker-capable executor: `docker`, `docker-autoscaler` or `kubernetes`. The `shell` executor is not supported.
  - For the SRT sandbox: `privileged = true`, or the ability to `unshare -m` / `unshare -rm`.

```toml
[[runners]]
  executor = "docker"
  tags = ["gitlab--duo"]
  [runners.docker]
    privileged = true
```

### 1.6 GitLab Credits

- Credits pay for Agent Platform usage. On-demand credits cost "$1 per credit used", and billing is at the top-level
  group.
- Premium and Ultimate users get per-user **included credits**, reset monthly. "Non-human subjects do not receive
  included credits."
- **Triggered flows bill the trigger's service account**, which draws from the monthly commitment pool or on-demand
  credits. In the Credits dashboard these show as an "Automated flow" row.
- Flows started from the UI also consume **CI/CD compute minutes**.

---

## 2. Custom agents

**What they are:** a system prompt plus a tool selection, stored in the **AI Catalog**, not in the repository.
Custom agents are **used in Agentic Chat** in the GitLab UI sidebar, VS Code (6.47.0+) and JetBrains (3.19.0+).
"A trigger cannot be created for a custom agent." They are chat-only. A custom flow "cannot call a specific custom agent".

**Creating one (UI):**
- **From a project:** AI > Agents > **New agent**. Fill in Display name, Description, Visibility
  (Private, Restricted or Public), **System prompt**, and **Available tools** from a dropdown. Then **Create agent**.
- **From Explore > AI Catalog > Agents > New agent:** same fields, plus "Managed by" (project). Only Private or Public
  are offered here.
- The managing project cannot be changed after creation. Edits go through Edit in the catalog and need no commit.

**Fields:**
- [source] Stored schema `agent_v1.json`:
  `{system_prompt: string (req), user_prompt?: string, tools: [int] (req, built-in tool IDs), mcp_tools?: [string] (max 100), mcp_servers?: [int]}`.
- Size limit: 80 KiB.

**Built-in tool names:** the docs list them in `agents/tools.md`. Examples:
- `create_merge_request_note`, `update_merge_request`, `submit_mr_review`, `get_pipeline_errors`, `get_job_logs`
- `gitlab_api_get`, `gitlab_graphql` (read-only), `list_vulnerabilities`, `run_glql_query`
- Some tools are **IDE-only for custom agents in Chat**: `read_file`, `edit_file`, `run_command`, `grep`, `notify_me_when`
  and others.

**Enabling:**
- **Enable** in a project also enables it in the top-level group. You can select up to 100 projects at once (19.2+).
- **AI > Agents > Enable agent from group** enables it per project.
- To use it: open the Duo sidebar on an issue, MR or epic, choose **Add new chat**, then pick the agent.

**On/off:** Group > Settings > GitLab Duo > "Allow custom agents".

**Versioning in the repo (yes, through a CI/CD component):**
- `ai_catalog.md` says: "The AI Catalog CI/CD component publishes the definitions in the `agents/` and `flows/`
  directories to the AI Catalog ... The component runs in tag pipelines."
- Component: `gitlab.com/components/ai-catalog`. Latest tag **`0.0.32`** (2026-10-08). The README says it is
  "in active development".

```yaml
# .gitlab-ci.yml
include:
  - component: $CI_SERVER_HOST/components/ai-catalog/catalog-sync@0.0.32
    inputs:
      group_id: <TOP_LEVEL_GROUP_ID>      # required when enable_in_project is 'true' (default)
      # agent_directory: agents            # default
      # flow_directory: flows              # default
      # flow_triggers: '[mention, assign, assign_reviewer]'   # template default for flows enabled in this project
      # public: 'true'                      # default visibility
      # enable_in_project: 'true'
# Needs CI variable CATALOG_SYNC_TOKEN: PAT or Group Access Token, scope api, Maintainer of the top-level group
# (a Project Access Token is enough only if enable_in_project: 'false').
```

```yaml
# agents/riskgate-explainer.yml  (component agent schema, additionalProperties: false)
name: "RiskGate Explainer"            # 3-255 chars, required
description: "Explains RiskGate scores on MRs"   # <=1024, required
public: true                          # optional
system_prompt: |                      # required
  You explain RiskGate risk scores ...
user_prompt: ""                       # optional
tools:                                # built-in tool names (enum in schemas/component/tools.json)
  - get_merge_request
  - list_merge_request_diffs
  - create_merge_request_note
mcp_tools: []                         # optional (e.g. orbit_query_graph)
mcp_servers: []                       # optional: AI Catalog MCP server IDs (integers)
consumers:                            # optional extra groups/projects to enable in
  - group_id: 123
    token_environment_variable: GROUP_123_TOKEN
    projects: [456]
# delete: true                        # deletes the catalog item on next tag push
```

How the component works:
- The `validate-items` job runs on every pipeline.
- `catalog-sync` runs on `$CI_COMMIT_TAG`. It creates or updates items through GraphQL (`aiCatalogAgentCreate`,
  `aiCatalogAgentUpdate`, `aiCatalogFlowCreate`, `aiCatalogFlowUpdate`, `aiCatalogItemConsumerCreate`,
  `aiFlowTriggerUpdate`).
- It commits `.ai-catalog-mapping.json` back to the default branch.
- The catalog bumps the **minor** version on each config change.
- Items enabled in other projects are **version-pinned**. The managing project always uses the latest version (18.10+).

---

## 3. Flow execution environment: `.gitlab/duo/agent-config.yml`

- Location: **`.gitlab/duo/agent-config.yml`**, read **only from the default branch**.
- Predefined CI variables "cannot" be used to configure it.

### 3.1 Supported keys (exact, from `agent-config-yaml.md`)

| Key | Type | Notes |
|---|---|---|
| `image` | string (1-512 chars) | Docker image. Default: `registry.gitlab.com/gitlab-org/duo-workflow/default-docker-image/workflow-generic-image`, UBI9-minimal, root, with Python 3.12, Node 20, Go 1.22, Ruby 3.3, Java 17, git, glab 1.120.0, SRT 0.0.77, duo-cli 9.27.0 |
| `setup_script` | string or [string] | Runs **before SRT and outside the sandbox**, with all env vars including the user's OAuth token |
| `network_policy.allowed_domains` | [string] (max 1000) | Wildcards like `*.domain.com` are allowed. A bare `"*"` is not |
| `network_policy.denied_domains` | [string] (max 1000) | |
| `network_policy.include_recommended_allowed` | bool, default `false` | Adds a curated list: PyPI, npm, Docker Hub, GitHub, `gcr.io`, `*.gcr.io`, `storage.googleapis.com`, `oauth2.googleapis.com`, `artifactregistry.googleapis.com`, `cloud.google.com`, `releases.hashicorp.com` and more. **Not** `monitoring.googleapis.com`, `run.googleapis.com`, `sts.googleapis.com` or `iamcredentials.googleapis.com` |
| `network_policy.allow_all_unix_sockets` | bool, default `false` | |
| `cache.paths` | string or [string] | Required for caching to do anything |
| `cache.key` | string or object | |
| `cache.key.files` | [string], max 10 | SHA of these files |
| `cache.key.prefix` | string | Needs `files`. CI variables are allowed |
| `id_tokens.<NAME>.aud` | string or [string] | Documented in `execution/_index.md` (19.2+), but **not** in the reference table. The token is exposed as `$<NAME>` |

Always allowed, and cannot be removed: `localhost`, `host.docker.internal`, the GitLab instance (`gitlab.com`,
`*.gitlab.com`), and the Duo Workflow Service domain.

Sandbox filesystem rules:
- Read of `~/.ssh` is denied.
- Writes are allowed to `./` and `/tmp`.
- `/var/tmp/.gitlab-sandbox` is write-protected.

### 3.2 Suggested RiskGate file (copy-paste; adjust the IDs)

```yaml
# .gitlab/duo/agent-config.yml  -- protect with CODEOWNERS
# image omitted -> default image (has python3.12 + SRT sandbox)
setup_script:
  - pip install --user -r requirements.txt
cache:
  key:
    files: [requirements.txt]
    prefix: riskgate
  paths: [.cache/pip]
id_tokens:
  GCP_ID_TOKEN:
    aud: https://iam.googleapis.com/projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/<POOL>/providers/<PROVIDER>
network_policy:
  include_recommended_allowed: true
  allowed_domains:
    - sts.googleapis.com
    - iamcredentials.googleapis.com
    - monitoring.googleapis.com
    - logging.googleapis.com
    - run.googleapis.com
    - "*.run.app"
```

GCP Workload Identity Federation against GitLab ID tokens is standard CI practice. The exact claim mapping for flow
jobs (for example whether `user_login` and `project_path` claims are present for a service-account composite job) is
**UNVERIFIED**. Map on `project_path` and `ref` conservatively, and test.

### 3.3 Variables inside flow jobs (from `execution-variables.md`)

**Available:**
- `CI_PROJECT_ID`, `CI_PROJECT_PATH`, `CI_DEFAULT_BRANCH`, `CI_JOB_TOKEN`, `CI_PIPELINE_ID`, `CI_JOB_URL`,
  `CI_REPOSITORY_URL`, `CI_WORKLOAD_REF` and others.
- `GITLAB_BASE_URL`, `GITLAB_PROJECT_PATH`, `GITLAB_TOKEN` (same as `DUO_WORKFLOW_GIT_HTTP_PASSWORD`, an OAuth token),
  `DUO_WORKFLOW_GOAL` (for example the issue URL), `DUO_WORKFLOW_DEFINITION`,
  `DUO_WORKFLOW_GIT_USER_NAME` / `_EMAIL` (the triggering human), `DUO_WORKFLOW_GIT_AUTHOR_*` (the service account),
  `AGENT_PLATFORM_GITLAB_VERSION`.

**Not available:**
- All custom CI/CD variables.
- `CI_SERVER_URL`, `CI_API_V4_URL`, `CI_COMMIT_SHA`, `CI_COMMIT_BRANCH`, `CI_COMMIT_REF_NAME`, `CI_PIPELINE_SOURCE`,
  `CI_REGISTRY`, `CI_REGISTRY_IMAGE`, `GITLAB_USER_*`.

**API auth from scripts:** `Authorization: Bearer $GITLAB_TOKEN`. Using `PRIVATE-TOKEN` returns 401.

### 3.4 Security notes

Changing `agent-config.yml` affects every user who triggers a flow later, because `setup_script` runs with the
*triggering user's* credentials. The docs recommend a protected default branch, plus
`CODEOWNERS: .gitlab/duo/agent-config.yml @group/security-reviewers`, plus approval rules.

### 3.5 Images

- **Custom image** needs `git` and `curl`.
  - Without SRT installed, there is **no sandbox and no egress filtering**.
  - Install SRT with `npm install -g @anthropic-ai/sandbox-runtime@0.0.77`. It needs `rg`, `bwrap` and `socat`.
- **Hardened image** (UID 1001, 19.0+):
  `registry.gitlab.com/gitlab-org/duo-workflow/default-docker-image/workflow-generic-image-hardened:<tag>`.
- **Registry auth:** project CI variables do not reach flow jobs. Put `DOCKER_AUTH_CONFIG` in the runner's `config.toml`
  instead. On GitLab.com with hosted runners, use a public image.

---

## 4. MCP: how Duo connects to external MCP servers

### 4.1 Where MCP works (as of 2026-10)

| Surface | External MCP? | How it is configured |
|---|---|---|
| Agentic Chat in **VS Code and JetBrains** | Yes | `mcp.json` (workspace or user) |
| Software Development Flow (IDE) | Yes | same |
| **GitLab Duo CLI** (`duo`, `glab duo cli`), interactive **and headless `duo run`** | Yes (CLI 8.81.0+) | same files |
| Agentic Chat in the **GitLab web UI** | No, for user-configured servers. The comparison table says "Run MCP tools: Yes, IDEs only". [source] Server-side, Workhorse acts as MCP client for the built-in GitLab MCP server, Orbit, and AI Catalog MCP servers attached to a custom agent | AI Catalog |
| **Custom agents** (UI or Chat) | Only through **AI Catalog MCP servers** (experiment, vetted list on GitLab.com) | AI Catalog > MCP tab, then the agent's "MCP servers" section |
| **Custom flows** (remote, CI) | **No documented support.** No MCP keys in `flow_v2.json`. [source] The CLI that runs inside the workload job does pre-warm the workspace MCP config, but whether the remote flow exposes those tools is **UNVERIFIED**. Do not rely on it | n/a |
| External agents (Claude Code and others) | Whatever the agent CLI supports inside its own job. The managed Claude agent runs with `--setting-sources ''`, so repo settings are ignored | inside `commands` |

### 4.2 Client config file: location and exact format

- **Workspace:** `<workspace or cwd>/.gitlab/duo/mcp.json`. It overrides user config for the same server name.
- **User:**
  - Linux and macOS: `~/.gitlab/duo/mcp.json`. Windows: `%APPDATA%\GitLab\duo\mcp.json`.
  - `$GLAB_CONFIG_DIR/duo/mcp.json` or `$XDG_CONFIG_HOME/gitlab/duo/mcp.json` when those variables are set.
  - VS Code: the "GitLab MCP: Open User Settings (JSON)" command.
- Restart the IDE or CLI after editing.
- In the CLI, `/mcp` shows server status. In VS Code, use "GitLab: Show MCP Dashboard".

Documented format (top-level key **`mcpServers`**):

```json
{
  "mcpServers": {
    "server-name": {
      "type": "stdio",
      "command": "path/to/server",
      "args": ["--arg1", "value1"],
      "env": { "ENV_VAR": "value" },
      "approvedTools": true
    },
    "http-server": {
      "type": "http",
      "url": "http://localhost:3000/mcp",
      "approvedTools": ["read_file", "search"]
    },
    "sse-server": { "type": "sse", "url": "http://localhost:3000/mcp/sse" }
  }
}
```

[source] Exact Zod schema from `gitlab-lsp` `packages/core/ai_configuration/src/mcp/config/schema.ts`:
- Common fields: `approvedTools: string[] | boolean`, `timeoutMs: positive int` (default 60000).
- `stdio`: `command` (required), `args`, `cwd`, `env: Record<string,string>`, and `sandbox` with
  `{sandboxEnabled, allowedDomains, allowRead, allowWrite, denyRead}`. A workspace config may only *narrow* sandbox
  settings.
- `sse` and `http`: `url` (required), `headers: Record<string,string>`, and `oauth2` with
  `{clientId, clientSecret, scopes}`. `"streamable-http"` is accepted as an alias of `"http"`.
- `${VAR}` expansion is applied only to plugin-provided configs (`args`, `env` values, `cwd`), **not** to normal
  workspace or user files.
- **Generate the file at runtime in CI** with real values, instead of committing secrets.
- A stdio server inherits only a default safe env from the parent: HOME, LOGNAME, PATH, SHELL, TERM and USER on POSIX,
  plus whatever you put in `env`. This is MCP TS SDK `getDefaultEnvironment()`, verified in SDK 1.17. gitlab-lsp uses
  `^1.29.0`, which I assume behaves the same.
- **Tip:** put a GCP external-account credentials JSON at `$HOME/.config/gcloud/application_default_credentials.json`,
  or set `GOOGLE_APPLICATION_CREDENTIALS` explicitly in `env`.

### 4.3 Approvals and allowlists

- **Group switch:** Settings > GitLab Duo > "Allow external MCP tools".
- **Per-tool approval:** "Tool Approval Required" dialog, with **Approve**, **Approve for Session** or **Deny**.
- **Persistent pre-approval:** set `approvedTools: true` or `approvedTools: [..]` in the config.
- **Headless `duo run`:** "Bypasses manual tool approvals and automatically approves all tools".
- **CLI flag:** `--dangerously-skip-permissions` (env `GITLAB_DANGEROUSLY_SKIP_PERMISSIONS`).
- **Group Owners can block MCP servers** in **AI > Governance > MCP Registry** (19.4 enforcement). This applies to web
  Agentic Chat only: "IDE and CLI clients configure MCP servers through local configuration files, which this setting
  does not control."
- **OAuth MCP servers:** the auth cache lives in `~/.mcp-auth/`.

### 4.4 Server-side "MCP servers in the AI Catalog" (custom agents)

- Experiment, behind flag `ai_catalog_mcp_servers` (18.10, `default_enabled: false`; rollout issue #587925 is labelled
  "rolling out").
- Requires group experiment and beta features turned on.
- Only HTTP transport, with auth **None** or **OAuth** (dynamic client registration supported).
- **On GitLab.com, groups cannot add servers.** The list is curated:
  - Linear `https://mcp.linear.app/mcp`
  - Atlassian `https://mcp.atlassian.com/v1/mcp`
  - Context7 `https://mcp.context7.com/mcp`
- Connect a server through Agent > Edit > **MCP servers**. All tools of the server become available, and they cannot be
  restricted per tool.
- Authenticate through **AI > MCP servers > Connect**.
- **Conclusion:** we cannot attach our own GCP monitoring MCP server to a custom agent on GitLab.com.

### 4.5 GitLab's own MCP server (the other direction)

- `https://gitlab.com/api/v4/mcp`, GA, HTTP transport recommended.
- Useful headers: `X-Gitlab-Mcp-Server-Tool-Name-Prefix` and `X-Gitlab-Enabled-Mcp-Server-Toolsets`.
- Claude Code setup: `claude mcp add -s user --transport http GitLab https://gitlab.com/api/v4/mcp`.
- Useful if an external agent or our monitoring job needs GitLab tools through MCP.

### 4.6 Recommended RiskGate monitoring-agent pattern (documented pieces only)

```yaml
# .gitlab-ci.yml (regular CI job, NOT a flow job -> custom CI variables available)
monitor-canary:
  stage: monitor
  image: python:3.12-slim
  id_tokens:
    GCP_ID_TOKEN:
      aud: https://iam.googleapis.com/projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/<POOL>/providers/<PROVIDER>
  variables:
    GITLAB_TOKEN: $RISKGATE_DUO_PAT          # human PAT, scope api (masked+hidden). duo CLI reads GITLAB_TOKEN
    GITLAB_BASE_URL: https://gitlab.com
  script:
    - apt-get update && apt-get install -y --no-install-recommends curl git ca-certificates
    # Duo CLI binary (URL pattern from images.md; check latest version in project 46519181 packages)
    - curl -fsSL "https://gitlab.com/api/v4/projects/46519181/packages/generic/duo-cli/9.27.0/duo-linux-x64" -o /usr/local/bin/duo && chmod +x /usr/local/bin/duo
    - pip install -r monitoring/requirements.txt
    - ./scripts/write-gcp-wif-creds.sh "$GCP_ID_TOKEN" > "$HOME/gcp-creds.json"   # external_account JSON
    - mkdir -p "$HOME/.gitlab/duo"
    - |
      cat > "$HOME/.gitlab/duo/mcp.json" <<EOF
      {"mcpServers":{"gcp-monitoring":{"type":"stdio","command":"python3",
        "args":["-m","monitoring.mcp_server"],
        "env":{"GOOGLE_APPLICATION_CREDENTIALS":"$HOME/gcp-creds.json","GCP_PROJECT":"$GCP_PROJECT"},
        "approvedTools":true}}}
      EOF
    - duo run --goal "Check canary health for revision $CANARY_REV using the gcp-monitoring MCP tools; if error rate > policy threshold call rollback and report" --output-format json > monitor.json
  artifacts: { paths: [monitor.json] }
```

- Exit codes: `0` means OK, `65` means a connection failure (`duo_workflow_connection_failure`), `1` means any other
  failure.
- `--output-format json` writes a single JSON document to stdout.
- Credits are billed to the PAT owner. **UNVERIFIED** for group or service-account tokens.
- The CLI needs "a default GitLab Duo namespace set, or an open project that has access to GitLab Duo". In CI, set the
  PAT user's default namespace to be safe.

---

## 5. Agent tool governance (`user/ai-governance/tool-governance.md`)

- Beta since 19.1. The flag `gitlab_duo_governance_settings` was removed in 19.4. Premium and Ultimate.
- **Controls:** per tool, per **access type**, one of three modes: **Always Allow**, **Always Ask** (inline approval
  card), **Always Deny** (the tool is hidden from the agent).
- **Access types:**
  - **Cloud**: runs on GitLab as the user, for example web Agentic Chat.
  - **Local**: IDE and CLI.
  - **Background**: runs as a service account with no human present, for example triggered flows and code review.
- **Default matrix:**

| Category | Default mode |
|---|---|
| Read (GitLab resources) | Allow |
| Read (local files) | Allow (since 19.5) |
| Read (agent session) | Allow |
| Write | Always Ask |
| Delete | Always Ask |

- **Background access only supports Allow or Deny.** "A tool with no configured background access rule defaults to
  Always Allow."
- Enforcement for background flows sits behind `duo_workflow_background_tool_governance`, which is **wip and off by
  default**. So today governance mostly affects Chat, IDE and CLI.
- **Configure:**
  - Group (Owner, top-level): **AI > Governance**, then pick a Mode per tool, then **Save changes**.
  - Project (Maintainer): **Settings > GitLab Duo > Change governance**.
  - Resolution order: project, then group, then default. A project rule may only be equal or stricter.
  - It fails closed: on errors, the agent gets no tools.
- **GitLab MCP server tools** are governed too (19.4, `duo_mcp_tool_governance`, on). They are classified from MCP
  annotations: `destructiveHint` maps to Delete, `readOnlyHint: true` to Read, `false` to Write, and no annotation to
  Delete.
- **MCP Registry tab:** block whole external MCP servers. This applies to web Chat only.
- The CLI's **auto mode** respects **Always Deny**.
- **RiskGate angle:** this is a good demo of "govern". For example, set `update_merge_request` or `create_commit` to
  Always Deny for background access in prod-critical projects, and show it in the AI Governance Dashboard (Ultimate,
  beta) and the AI audit events report.

---

## 6. AI Catalog: publishing, visibility, enabling, service accounts

- **Item types:** custom agent, flow, external agent ("third-party flow"), and since 18.10 MCP servers. [source] There is
  also a `skill_v1` schema.
- **Location of definitions:** "Item definitions are stored in the AI Catalog instead of the repository." Use the
  CI/CD component in §2 for GitOps.
- **Visibility** (agents, external agents and flows):
  - **Public:** anyone can view or enable it.
  - **Private:** only members of the managing project can view it, and only the managing project can enable it.
    The top-level group Owner can also view private flows.
  - **Restricted** (19.3+, GA 19.4): any project in the managing project's top-level group. Not shown in Explore.
    Can only be created from a project page.
- **Size limits:**

| Item | Max size |
|---|---|
| Custom agent | 80 KiB |
| Flow YAML | 40 KiB |
| External agent YAML | 40 KiB |

- **Versioning:** a semver minor bump on each config change, versions are immutable.
  - Group enablement pins the latest version, and other projects pin the group's version.
  - The managing project tracks latest (18.10+).
  - Update a pin with **AI > Agents/Flows > View latest version > Update to x.y.z**.
- **Enable a flow** (Maintainer):
  - Steps: AI > Flows > Managed > select flow > **Enable** > choose up to 100 projects > **Add triggers** (event type
    plus action) > **Enable**.
  - This also enables the flow at the top-level group.
  - It **creates a service account `ai-<flow>-<group>`** in the top-level group and adds it to the project with the
    **Developer** role.
  - Disabling the flow removes the service account and triggers.
- **Composite identity:**
  - Token = the human (primary) plus the service account (secondary, Developer). The effective permission is the more
    restrictive of the two.
  - The OAuth token is limited to the `ai_workflows` and `mcp` scopes. The CI job token is further limited by job-token
    permissions.
  - Commits are *committed by* the human and *authored by* the service account. MRs are attributed to the human, which
    satisfies segregation-of-duties rules.
  - **Consequence for auto-merge:** if "Prevent approval by author" is on, the triggering human cannot approve the
    agent's MR.
- **Foundational flow service accounts** are named `duo-<flow>-<top-level-group>`. Example mention handle:
  `@duo-developer-<namespace>`.
- **Confine the catalog:** Group > Settings > GitLab Duo > Data and privacy > "Confine the AI Catalog to this group".
- **Triggers** (AI > Triggers > **New flow trigger**, Maintainer):
  - Fields: Description; Conditions (one per event); **Service account** (the composite identity); **Configuration
    source**, either AI Catalog or "Configuration path".
  - "Configuration path" needs flag `ai_catalog_create_third_party_flows`, which is beta and `default_enabled: false`.
    In practice it is **not available on GitLab.com**.
  - Event types and actions:

| Event type | Actions or filters |
|---|---|
| Mention, Assign, Assign reviewer | none |
| Pipeline events | Running, Passed, Failed, Canceled. [source] filter fields also include `object_attributes.source`, `.ref`, `.default_branch`, `merge_request.title` |
| Merge request | Approved, Created (19.4), Marked ready, Merge conflict. Merged is behind flag `merge_request_merged_flow_trigger`, off |
| Work item | Created, Status changed (optional status filter, 19.4) |

  - [source] There are hidden types `commit_to_default_branch` (not offered in the UI) and `scheduled`. Scheduled is a
    cron-like trigger with presets such as EVERY_15_MINUTES and HOURLY. It needs flags `ai_flow_schedules` and
    `autonomous_service_account_execution`, both off.
  - Triggers can be toggled on or off (19.4).
- **Starting a flow without a trigger:** in Agentic Chat, the `/flow:<flow-slug> <goal>` slash command (GA 19.5).
  Flows started this way are not covered by Chat tool approvals.

---

## 7. External agents (Claude Code, Codex, Amazon Q, Gemini)

- Premium and Ultimate. The flag note says "enabled for verified customers ... contact GitLab support".
- **On GitLab.com you cannot create custom external agents.** Use a GitLab-managed one:
  - **Claude Agent by GitLab**: AI Catalog item `2337`, version 1.2.0. It uses GitLab-managed credentials, so no
    Anthropic key is needed.
  - **Codex Agent by GitLab**: item `2334`.
  - **Amazon Q** (`2332`) and **Develop with Gemini** (`2331`) need your own credentials as project CI variables.
    Gemini uses `GOOGLE_CREDENTIALS`, `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION`.
- **Enable:** like a flow. Pick triggers. A service account `ai-<agent>-<group>` is created. Use it by mentioning,
  assigning, or requesting review from the service account.
- To let it push, you may need **branch rules** for `^duo/(fix|feature|refactor|docs)/.*`.
- **Configuration YAML schema** ([source] `third_party_flow_v1.json`, `additionalProperties: false`):

```yaml
image: node:22-slim                 # required
commands: [ "..." ]                 # required, list of shell strings
injectGatewayToken: true            # optional -> AI_FLOW_AI_GATEWAY_TOKEN, AI_FLOW_AI_GATEWAY_HEADERS
variables: [ADDITIONAL_INSTRUCTIONS] # optional: names of project CI/CD variables passed into the job
id_tokens:                          # optional (19.2+), max 20
  VAULT_ID_TOKEN: { aud: https://vault.example.com }
report_artifacts: { <name>: [paths] }  # optional, undocumented (max 20)  -- UNVERIFIED semantics
yaml_definition: "..."              # internal
```

- **Injected variables:**
  - `AI_FLOW_CONTEXT`: the parent object as JSON, including MR diff and comments.
  - `AI_FLOW_INPUT`: the user's comment.
  - `AI_FLOW_EVENT`, for example `mention`.
  - `AI_FLOW_GOAL`: only with flag `ai_flow_trigger_goals`, which is off.
  - `AI_FLOW_GITLAB_TOKEN`: OAuth, `ai_workflows` scope. **Must** be sent as `Authorization: Bearer`.
  - `AI_FLOW_GITLAB_HOSTNAME` and `AI_FLOW_PROJECT_PATH`.
- **Project CI variables usable by all external agents:** `GITLAB_TOKEN_<integration>`, `GITLAB_HOST`,
  `ADDITIONAL_INSTRUCTIONS`.
- **Gateway endpoints:**
  - Anthropic: `ANTHROPIC_BASE_URL="https://cloud.gitlab.com/ai/v1/proxy/anthropic"`, with
    `ANTHROPIC_AUTH_TOKEN=$AI_FLOW_AI_GATEWAY_TOKEN` and `ANTHROPIC_CUSTOM_HEADERS=$AI_FLOW_AI_GATEWAY_HEADERS`.
  - OpenAI: `https://cloud.gitlab.com/ai/v1/proxy/openai/v1`.
  - Supported Claude models include `claude-sonnet-4-6`, `claude-opus-4-6` and `claude-haiku-4-5-20251001`.
- **glab with the OAuth token:** write `~/.config/glab-cli/config.yml` with `is_oauth2: "true"`. The full example is in
  `external_examples.md`.
- The managed Claude agent runs:
  `claude --allowedTools="Bash(glab:*),Bash(git:*)" --permission-mode acceptEdits --setting-sources '' --verbose --output-format stream-json -p "...$AI_FLOW_CONTEXT...$AI_FLOW_INPUT...$ADDITIONAL_INSTRUCTIONS"`.
  The only customization hook on GitLab.com is the **`ADDITIONAL_INSTRUCTIONS`** project CI variable.
- **Manual config file** (`.gitlab/duo/flows/claude.yaml` plus a hand-made service account with a PAT holding
  `write_repository`, `api` and `ai_features`, plus a trigger with "Configuration path"): documented under the
  "Create a custom external agent" section, which is marked **Offering: GitLab Self-Managed**. It needs
  `ai_catalog_create_third_party_flows`. **Not usable on GitLab.com.**
- **Security:** no GitLab prompt scanning, and weaker network isolation than native flows.

---

## 8. Foundational flows relevant to RiskGate

The `workflow_definition` identifiers below come from public GraphQL `aiCatalogItems` (field `foundationalFlowReference`).

| Flow | ID | What it does | How it starts |
|---|---|---|---|
| **Code Review** | `code_review/v1` (item 1796) | Agentic MR review: pre-scan context, then review. Supports `.gitlab/duo/mr-review-instructions.yaml` but **not** AGENTS.md. Limits: 10k-line files are diff-only, about 1 MiB context. 19.5 can approve or request changes when flag `duo_code_review_decisions` is on (off by default); Duo's approval does **not** count toward required approvals | Assign `@GitLabDuo` as reviewer, `/assign_reviewer @GitLabDuo`, or mention `@GitLabDuo`. **Automatic reviews**: project Settings > Merge requests. Re-review on push (19.5). Exclusions in `.gitlab/duo/mr-review-automated-rules.yaml` (`exclude: {target_branches, source_branches, authors}` globs). Agentic Chat. **REST API** (experiment, 19.4) |
| **Fix CI/CD Pipeline** | `fix_pipeline/v1` (1800) | Reads failed job logs (last 150 KiB only), the MR diff and the repository. On an MR pipeline it posts **inline code suggestions** (19.2+). Otherwise it opens a fix MR. Honors AGENTS.md | "Fix pipeline with Duo" button on the MR or pipeline page, Agentic Chat, REST API (`source_branch` auto-filled) |
| **Developer** | `developer/v1` (1799) | Issue to draft MR. Also iterates on review feedback, splits MRs, resolves conflicts, does research. Uses AGENTS.md, `agent-config.yml`, and workspace subagents in `.agents/agents/*.md` (experiment) | Assign the Duo Developer service account to an issue, the **Implement** button, mention `@duo-developer-<namespace>` (the trigger needs Mention and Assign events), Agentic Chat, REST API |
| **Software Development** | `software_development` | IDE-only (VS Code 6.85+, JetBrains 3.40+, Visual Studio 0.79+). Plans, then executes locally. Can use MCP | IDE Flows tab |
| Risk Assessment | `risk_classification/v1` (1014087) | See §0.7. Behind flags | Internal |
| Others | `security_review/v1` (Ultimate, beta), `sast_fp_detection/v1`, `secrets_fp_detection/v1`, `resolve_sast_vulnerability/v1`, `recommend_reviewers/v1`, `convert_to_gl_ci/v1`, `workplan/v1`, `readiness_score/v1` | | |

- **On/off:** Group > Settings > GitLab Duo > Flow execution > per-flow checkboxes. Project > Settings > General >
  GitLab Duo toggles.
- **Prerequisites for all of them:** runner (hosted is fine), push rules if used, `agent-config.yml` recommended.
- The ai_workflows token can reach the Projects, Search, Pipelines, Jobs, Job Artifacts, Deployments, Merge Requests,
  Epics, Issues, Notes, Usage Data and Metadata APIs. Per the Software Development Flow doc and §0.1, the write scope is
  narrower.

---

## 9. Duo features usable from CI/CD (automation hooks)

1. **GitLab Duo CLI headless.** GA in 19.2, latest release v9.28.1 (2026-10-08).
   - Run it as `duo run --goal "<prompt>"` or `glab duo cli run --goal "<prompt>"`. glab 1.107.0+ is needed;
     the latest glab is v1.122.0.
   - **Install:** `bash <(curl -fsSL https://gitlab.com/gitlab-org/editor-extensions/gitlab-lsp/-/raw/main/packages/cli/app/scripts/install_duo_cli.sh)`,
     or download the generic package `.../projects/46519181/packages/generic/duo-cli/<ver>/duo-linux-x64`.
   - **Auth:** `GITLAB_TOKEN` or `GITLAB_OAUTH_TOKEN` (PAT, `api` scope). Optional `GITLAB_BASE_URL` / `GITLAB_URL`.
   - **Useful flags:**
     - `--output-format json`
     - `--model <gitlab_identifier>` or `GITLAB_DUO_MODEL`, for example `claude_sonnet_4_6`
     - `--flow-config <file.yaml | inline json/yaml>` runs a **flow registry YAML locally in CI**
     - `--flow-config-id`, `--flow-version`
     - `--workflow-type` (for example `chat`, `software_development`)
     - `--agents '<json [{name,description,prompt,toolset}]>'`
     - `--existing-session-id`, `--approval true|false|once`, `--rejection-reason`
     - `--ai-context-items '<json>'`
     - `--dangerously-skip-permissions`
     - `--sandbox` (experimental)
   - It also reads `AGENTS.md`, `.gitlab/duo/chat-rules.md` and `skills/*/SKILL.md`. MCP is configured as in §4.2.
   - **`duo run --flow-config`** is the best way to run RiskGate's own versioned flow YAML from an MR pipeline. It
     avoids both the human-trigger restriction and the default-branch-only rule. Whether every flow component type
     behaves the same locally as in remote "ambient" execution is **UNVERIFIED**.
   - **`duo export --existing-session-id <id> --output-format json`** exports a session transcript and summary, which is
     good for audit artifacts.
   - **`duo settings validate --output-format code-quality`** emits a Code Quality report for CI.
2. **Flows REST API.** `POST /api/v4/ai/duo_workflows/workflows` (Premium and Ultimate). Attributes:
   - `project_id`, `goal`
   - `workflow_definition` (for example `developer/v1`, `code_review/v1`, `fix_pipeline/v1`), **or**
     `ai_catalog_item_consumer_id` for our custom flow
   - `start_workflow: true`, `merge_request_id`, `issue_id`, `source_branch`, `image`, `environment`, `agent_privileges`
   - `allow_agent_to_request_user: false`, which lets the agent run to completion without user input
   - `additional_context`, plus `callback_hook_id` and `client_reference` (webhook callbacks, experiment, flag
     `duo_flow_callback_hooks` off)

   Other endpoints:
   - `POST .../workflows/:id/restart`
   - `GET .../workflows/:id/trace.jsonl`
   - `GET .../workflows/agent_privileges`. Privileges: 1 `read_write_files`, 2 `read_only_gitlab`,
     3 `read_write_gitlab`, 4 `run_commands`, 5 `use_git`, 6 `run_mcp_tools`.

   Look up the consumer ID with GraphQL:
   `aiCatalogConfiguredItems(projectId: "gid://gitlab/Project/<id>") { nodes { id item { name } } }`.
   Use the numeric suffix of `gid://gitlab/AiCatalogItemConsumer/<n>`.

   A CI job that calls this with a **human PAT** stored as a masked variable is a plausible way to chain from the
   pipeline into a flow, for example "deploy done, start the monitoring flow". Whether this counts as human-initiated
   for every policy is **UNVERIFIED**. With flag `enforce_composite_identity_for_api_started_workflows` (off by
   default), the flow must have a service account, and catalog flows do.
3. **Code Review from CI:** the same API with `workflow_definition: "code_review/v1"` and `goal: "<MR IID or URL>"`.
4. **AI Catalog sync component** in tag pipelines (§2), to version agents and flows.
5. **Webhook callbacks:** flow lifecycle events (`flow.started`, `flow.progress`, `flow.completed`, `flow.failed`) to a
   project or group webhook with `duo_flow_callback_enabled`. Experiment, flag off.
6. **GitLab Duo flow sessions:** **AI > Sessions** shows the CI job log link. Sessions are retained 30 days after the
   last activity.
7. **HumanInputComponent checkpoints** (flow YAML): pausing creates a To-Do ("Duo Workflow approval required") and an
   email. A human chooses Approve, Reject or Modify in the Sessions UI. This is the natural place for RiskGate's
   "medium = supervised" approval, if it is done inside a flow.

---

## 10. Customization files (repo-versioned, apply to Chat and flows)

```
AGENTS.md                         # Chat + flows (not Code Review). Custom flows must read it via input
                                  #   - from: "context:inputs.user_rule"  as: "agents_dot_md"  optional: true
skills/<name>/SKILL.md            # or .agents/skills/<name>/SKILL.md (Agent Skills standard)
.agents/agents/<name>.md          # workspace subagents for Developer Flow (experiment)
.gitlab/duo/chat-rules.md         # custom rules
.gitlab/duo/mr-review-instructions.yaml   # Code Review Flow
.gitlab/duo/mr-review-automated-rules.yaml # auto-review exclusions
.gitlab/duo/agent-config.yml      # flow CI execution env
.gitlab/duo/mcp.json              # MCP client workspace config (IDE/CLI)
```

`mr-review-instructions.yaml` format:

```yaml
instructions:
  - name: RiskGate policy files
    fileFilters: [".riskgate/**", "infra/**/*.tf", "!**/*_test.py"]
    instructions: |
      1. Flag any change that lowers risk thresholds in .riskgate/policy.yml
      2. Flag IAM / Cloud Run ingress changes in Terraform
```

Linter: `ruby -r ./review_instructions_linter.rb -e '...' .gitlab/duo/mr-review-instructions.yaml`.
The script is at `gitlab-org/gitlab` `ee/lib/gitlab/duo/administration/review_instructions_linter.rb`.

---

## 11. Setup checklist for RiskGate (in order)

1. Create a public project under a **group** that has Duo (hackathon sandbox or Ultimate trial) and the MIT license.
   Push an initial commit.
2. Top-level group > Settings > GitLab Duo > Change configuration:
   - Agent Platform on.
   - Experiment and beta features on.
   - Allow flow execution and foundational flows (Code Review, Developer, Fix CI/CD Pipeline).
   - Allow custom agents and flows.
   - Allow external MCP tools.
   - Network access: **Allow projects to extend network sandbox settings** (or add GCP domains at group level).
3. Project > Settings > General > GitLab Duo: toggles on. Check the **CI/CD runner** row (hosted runners are fine).
4. Merge `.gitlab/duo/agent-config.yml` (§3.2) to `main`. Add a CODEOWNERS entry for it.
5. If push rules are used: allow the service-account emails and `^duo/(fix|feature|refactor|docs)/.*`.
6. Protected branch `main`: decide who can merge. Flows cannot merge (§0.1). Use a project access token
   (`RISKGATE_BOT_TOKEN`, `api`, Maintainer) in a CI job to merge or set auto-merge for low risk.
7. Put flow YAML in `flows/` and agent YAML in `agents/`. Add the `components/ai-catalog/catalog-sync@0.0.32`
   component. Add a `CATALOG_SYNC_TOKEN` variable (group-maintainer PAT or group access token). Tag to publish and
   enable.
8. Configure triggers in AI > Triggers, or through component `consumers[].trigger_types`. Examples:
   `merge_request` with action `created` or `ready`, `assign_reviewer`, `pipeline_hooks` with status `failed`.
   Remember they are human-only.
9. Monitoring: a regular CI job with `duo run` plus MCP config (§4.6), and ID-token GCP WIF.
10. Governance demo: AI > Governance rules, the AI audit events report, and the AI Governance Dashboard (Ultimate).
11. Verify credits: service-account (trigger) usage needs pool or on-demand credits.

---

## 12. UNVERIFIED and open questions

- Whether flag `ai_catalog_mcp_servers` (AI Catalog MCP servers) and `mcp_client` (Workhorse MCP client) are fully
  enabled on GitLab.com today. Both rollout issues are labelled "rolling out", and the notes need auth.
- Whether remote custom flows load `.gitlab/duo/mcp.json` from the cloned repo. The CLI code pre-warms MCP config, but
  this is not documented, and server-side tool injection for non-chat definitions looks absent.
- Whether `duo run --flow-config` in a normal CI job behaves exactly like remote ambient flow execution: all component
  types, `HumanInputComponent`, and the `context:inputs.*` that Rails normally supplies.
- Whether a flow started through the REST API with a human PAT from a CI job is accepted in every case, and which
  subject is billed for it.
- Whether trial or included-credits-only namespaces can run trigger-based flows, given that service accounts get no
  included credits.
- The ID-token claim set for flow workload jobs, and therefore exact GCP WIF attribute conditions.
- The default of "Allow projects to extend network sandbox settings" on GitLab.com groups.
- Whether managed external agents (Claude 2337) are available to our group without contacting support, given the
  "enabled for verified customers" note.
- Whether `CI_JOB_TOKEN` inside a flow job can trigger pipelines (for example a rollback pipeline).
- The meaning of `report_artifacts` in the external agent schema. It is present in the source, not in the docs.
- The tier discrepancy for tool governance: the index table shows Free, the page header says Premium and Ultimate.

---

## 13. Sources

Docs (docs.gitlab.com paths; source fetched from `gitlab-org/gitlab` `doc/` on master, 2026-10-09):
- https://docs.gitlab.com/user/duo_agent_platform/ (prerequisites, feature and tier table)
- https://docs.gitlab.com/user/duo_agent_platform/turn_on_off/
- https://docs.gitlab.com/user/duo_agent_platform/flows/ and https://docs.gitlab.com/user/duo_agent_platform/flows/custom/
- https://docs.gitlab.com/user/duo_agent_platform/flows/execution/
- https://docs.gitlab.com/user/duo_agent_platform/flows/execution/agent-config-yaml/
- https://docs.gitlab.com/user/duo_agent_platform/flows/execution/execution-variables/
- https://docs.gitlab.com/user/duo_agent_platform/flows/execution/images/
- https://docs.gitlab.com/user/duo_agent_platform/flows/execution/security-considerations/
- https://docs.gitlab.com/user/duo_agent_platform/environment_sandbox/
- https://docs.gitlab.com/user/duo_agent_platform/flows/foundational_flows/
- https://docs.gitlab.com/user/duo_agent_platform/flows/foundational_flows/code_review/
- https://docs.gitlab.com/user/project/merge_requests/developer/
- https://docs.gitlab.com/ci/pipelines/fix_pipeline/
- https://docs.gitlab.com/editor_extensions/software_development/
- https://docs.gitlab.com/user/duo_agent_platform/flows/webhook_callbacks/
- https://docs.gitlab.com/user/duo_agent_platform/agents/custom/ and https://docs.gitlab.com/user/duo_agent_platform/agents/tools/
- https://docs.gitlab.com/user/duo_agent_platform/agents/external/ and https://docs.gitlab.com/user/duo_agent_platform/agents/external_examples/
- https://docs.gitlab.com/user/duo_agent_platform/agents/foundational_agents/
- https://docs.gitlab.com/user/duo_agent_platform/ai_catalog/
- https://docs.gitlab.com/user/duo_agent_platform/triggers/
- https://docs.gitlab.com/user/duo_agent_platform/composite_identity/
- https://docs.gitlab.com/user/duo_agent_platform/sessions/
- https://docs.gitlab.com/user/duo_agent_platform/troubleshooting/
- https://docs.gitlab.com/user/duo_agent_platform/model_selection/
- https://docs.gitlab.com/user/duo_agent_platform/customize/ (plus `agents_md`, `custom_rules`, `agent_skills`, `workspace_subagents`, `review_instructions`)
- https://docs.gitlab.com/user/gitlab_duo/model_context_protocol/mcp_clients/
- https://docs.gitlab.com/user/gitlab_duo/model_context_protocol/ai_catalog_mcp_servers/
- https://docs.gitlab.com/user/model_context_protocol/mcp_server/
- https://docs.gitlab.com/user/ai-governance/tool-governance/
- https://docs.gitlab.com/user/gitlab_duo_chat/agentic_chat/
- https://docs.gitlab.com/user/gitlab_duo_cli/ (`set_up`, `use`)
- https://docs.gitlab.com/api/duo_agent_platform_flows/
- https://docs.gitlab.com/subscriptions/gitlab_credits/ and https://docs.gitlab.com/subscriptions/free_trials/
- https://docs.gitlab.com/administration/gitlab_duo/configure/access_control/
- https://docs.gitlab.com/user/get_started/get_started_agent_platform/

Source code and other primary sources:
- AI Catalog CI/CD component: https://gitlab.com/components/ai-catalog (README, `templates/catalog-sync.yml`, `schemas/component/*.json`, `examples/`; tag 0.0.32)
- Duo CLI reference: https://gitlab.com/gitlab-org/editor-extensions/gitlab-lsp/-/blob/main/packages/cli/app/docs/cli-reference.md
- MCP config schema: `gitlab-lsp` `packages/core/ai_configuration/src/mcp/config/schema.ts`, `utils/get_mcp_config_path_candidates.ts`, `client/transport/transport_factory.ts`
- glab duo docs: https://gitlab.com/gitlab-org/cli/-/tree/main/docs/source/duo
- GitLab source: `lib/api/merge_requests.rb` (`mr_update?`/`mr_create?`), `lib/api/{deployments,releases,ci/pipelines,ci/jobs,branches,notes,commits,labels,tags,files}.rb`, `ee/app/services/ai/duo_workflows/mcp_config_service.rb`, `ee/app/models/ai/flow_trigger.rb`, `ee/app/assets/javascripts/ai/duo_agents_platform/constants.js`, `app/validators/json_schemas/ai_catalog/{agent_v1,third_party_flow_v1,flow_v2,skill_v1}.json`
- Feature flag YAMLs: `config/feature_flags/**` and `ee/config/feature_flags/**` (`ai_catalog_mcp_servers`, `mcp_client`, `ai_catalog_create_third_party_flows`, `ai_flow_schedules`, `autonomous_service_account_execution`, `allow_flow_originated_cloud_event_triggers`, `merge_request_merged_flow_trigger`, `duo_workflow_background_tool_governance`, `duo_mr_risk_classification`, `show_duo_mr_risk_classification_widget`, `duo_flow_callback_hooks`, `ai_flow_trigger_goals`, `dap_allow_client_injected_mcp_tools`)
- Foundational flow config: https://gitlab.com/gitlab-org/modelops/applied-ml/code-suggestions/ai-assist/-/blob/main/duo_workflow_service/agent_platform/v1/flows/configs/risk_classification/1.0.0.yml
- Public GraphQL `aiCatalogItem` / `aiCatalogItems` on https://gitlab.com/api/graphql (items 2337, 2334, 1796-1800, 1014087 and others)
- MCP TS SDK stdio env behavior: https://unpkg.com/@modelcontextprotocol/sdk@1.17.0/dist/esm/client/stdio.js
