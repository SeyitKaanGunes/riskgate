# GitLab Duo configuration

RiskGate runs two custom flows and one custom agent on the GitLab Duo Agent Platform. This folder holds the
project-level Duo configuration; the flow and agent definitions live in `flows/` and `agents/`.

| File | What it is | Used by |
|---|---|---|
| `agent-config.yml` | Execution environment of every flow session: installs the `riskgate` package, allows egress to Cloud Run and PyPI, and issues the `RISKGATE_ID_TOKEN` OIDC token (`aud: riskgate`). | Flow CI jobs (read from the **default branch only**) |
| `mcp.json.example` | Client config for the `riskgate-ops` MCP server. Copy it to your user config and fill in the URL and key. | VS Code / JetBrains Agentic Chat, Duo CLI |
| `mr-review-instructions.yaml` | Custom instructions for GitLab Duo Code Review (guardrail files, infrastructure, source, tests). | Duo Code Review flow |
| `../../flows/riskgate-delivery.yml` | Delivery flow: issue → plan → MR → semantic review → CI → fix loop → handoff. | AI > Flows |
| `../../flows/riskgate-incident.yml` | Incident flow: rolled-back canary → investigation → verified revert MR. | AI > Flows, Flows REST API |
| `../../agents/riskgate-explainer.yml` | Read-only Agentic Chat agent that explains a merge request's risk decision. | AI > Agents |

All of these paths are guarded: the `self-modification` hard rule in `.riskgate/policy.yml` forces any MR
that touches them to `assisted`, so agents cannot loosen their own configuration.

## Validate

```sh
python scripts/duo/validate_flows.py                      # flows/*.yml and agents/*.yml
python scripts/duo/export_flow.py flows/riskgate-delivery.yml   # bare definition for the GitLab UI
```

The validator checks each flow `definition` against GitLab's schema (`tools/schemas/flow_v2.json`, vendored
from `gitlab-org/gitlab`) and lints what the schema cannot see: a 40 KiB size limit, exactly one outgoing
router per component, a `default_route` on every conditional router, Jinja variables against component
inputs, DeterministicStep parameters, tool names (unknown names are silently dropped by GitLab), at most
8 tools per agent, `project_id` for agents with GitLab tools, and human-input gates.

## Flows

**Create:** AI > Flows > New flow, paste the output of `export_flow.py`, set the display name and
description from the file. (Or publish `flows/` and `agents/` with the `components/ai-catalog/catalog-sync`
CI component; the files already use its wrapper format.)

**Enable and trigger:**
- `RiskGate Delivery`: triggers **Work item created** and **Mention**. It only acts on issues labelled
  `riskgate` (the `RiskGate task` issue template adds it) or when it is mentioned on an issue; it skips
  incident issues.
- `RiskGate Incident`: trigger **Mention** on an incident issue. CI also starts it through the Flows REST API
  (`riskgate incident --start-flow`); set the CI variable `RISKGATE_INCIDENT_FLOW_CONSUMER_ID` to the
  enabled flow's AI Catalog consumer id.

Flow tokens cannot merge, approve or deploy. Flows plan, write code, open MRs, review and label; the CI risk
gate (`riskgate gate`) decides and enforces.

### Deterministic steps and the run directory

Every routing decision comes from `python3 -m riskgate.flowctl <command>` (also installed as
`riskgate-flow`). Each command prints exactly one route token without a newline, so routers match
`"Exit code: 0\n<token>"`; anything unexpected prints `error` and falls through to the router's
`default_route`. Logs go to `.riskgate/run/log.txt` in the flow job.

| Command | Tokens | Reads | Writes |
|---|---|---|---|
| `init` | `go` `skip` | `goal.txt`, `resource_url.txt`, `work_item_url.txt` | `state.json` |
| `plan-gate` | `proceed` `approve` | `plan.json`, policy | approval note on the issue |
| `find-mr` | `found` `missing` | `mr.json` | `state.json` (MR) |
| `post-semantic` | `posted` `skipped` | `semantic.json` | semantic note on the MR; archives `semantic-<n>.json` |
| `wait-pipeline [--max-seconds 100]` | `passed` `failed` `running` `none` `canceled` `timeout` | MR head pipeline | `state.json` |
| `fix-attempt` | `retry` `exhausted` | policy `flow.max_fix_attempts` | `state.json` |
| `handoff` | `hands-off` `supervised` `assisted` `unknown` | MR label, report note | handoff note on the issue |
| `escalate --reason auto\|rejected` | `done` | `state.json`, `fix-<n>.json` | notes; `riskgate::assisted` (or `::blocked`) on the MR |
| `incident-init` | `ok` `no_context` | `goal.txt`, incident issue, riskgate-ops MCP | `incident.json` |
| `remediation-route` | `revert` `none` | `remediation.json` | |
| `revert` | `opened` `failed` | `incident.json`, the offending MR | revert MR (`RiskGate-Revert-Of: !N`) |
| `incident-close` | `done` | `incident.json`, `remediation.json` | close-out notes |

Agents write these files (all in `.riskgate/run/`, which is gitignored):
`plan.json` (planner), `mr.json` (developer), `semantic.json` (semantic reviewer), `fix-<n>.json` (fixer,
whose commits carry the trailer `RiskGate-Fix-Attempt: <n>`), `remediation.json` (investigator).

## Custom agent

AI > Agents > New agent: copy `name`, `description`, `system_prompt` and the `tools` from
`agents/riskgate-explainer.yml`. Enable it, then open Agentic Chat on a merge request and ask
"Why was !12 supervised?". It only has read tools.

## MCP clients

`riskgate-ops` (Cloud Run) exposes service health, revisions, traffic, decisions, area trust and the policy
over MCP. It is used by:
1. the incident flow, through `riskgate-flow incident-init`, which authenticates with the flow job's
   `RISKGATE_ID_TOKEN` (no stored secret);
2. people in VS Code / JetBrains Agentic Chat or the Duo CLI: copy `mcp.json.example` to
   `~/.gitlab/duo/mcp.json` (Windows: `%APPDATA%\GitLab\duo\mcp.json`), set the URL and a key from
   `RISKGATE_OPS_KEYS`. Read tools are pre-approved; `rollback` asks for approval every time;
3. the CI job `monitor:agent`, which writes its own config at run time.

Never commit a filled-in `mcp.json`: header values are sent literally, and `.gitlab/duo/mcp.json` is
gitignored. The group setting **Allow external MCP tools** must be on.

## Prerequisites

- Top-level group: Duo Agent Platform on, custom flows and agents allowed, and **Allow projects to extend
  network sandbox settings** on (otherwise `allowed_domains` here is ignored).
- `agent-config.yml` merged to the default branch before the first flow run.
- Flow jobs get no custom CI/CD variables: the ops URL comes from `.riskgate/config.yml` (`urls.ops`) and
  credentials from `id_tokens`.
