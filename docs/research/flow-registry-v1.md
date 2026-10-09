# GitLab Duo Agent Platform: Flow Registry v1 YAML (custom flows) reference

Research date: 2026-10-09. Written for RiskGate (GitLab Transcend "Life After Code" hackathon).

This page gives the exact YAML syntax for a **custom flow**: the flow you paste into
**AI > Flows > New flow** (or publish from the VS Code flow builder) and run from triggers.
Most statements here were checked against the source code or the JSON schema, not only the prose docs.
Anything I could not confirm is marked **UNVERIFIED**.

---

## 0. Sources and how current they are

| # | Source | What it is | Last commit seen |
|---|--------|------------|------------------|
| S1 | https://gitlab.com/gitlab-org/modelops/applied-ml/code-suggestions/ai-assist/-/blob/main/docs/flow_registry/v1.md | The v1 spec, which describes the whole framework. | 2026-10-09 (tool-approval feedback commit). The `external` interaction_type was added 2026-10-08. |
| S2 | .../ai-assist/-/blob/main/docs/flow_registry/index.md | Framework guide covering IO, routers, `flow.inputs` and envelopes. | 2026-10-05 |
| S3 | https://gitlab.com/gitlab-org/gitlab/-/blob/master/app/validators/json_schemas/ai_catalog/flow_v2.json | **The JSON schema GitLab Rails applies to custom-flow YAML.** It is authoritative for custom flows and sets `additionalProperties: false` everywhere. | 2026-09-29 |
| S4 | https://docs.gitlab.com/user/duo_agent_platform/flows/custom_flows_schema/ (source: `doc/user/duo_agent_platform/flows/custom_flows_schema.md`) | Restricted fields, goal value per trigger, `coding_environment`. | 2026-08-08 (GitLab 19.3) |
| S5 | https://docs.gitlab.com/user/duo_agent_platform/flows/custom/ | Create, enable and trigger flows, and the `GITLAB_TOKEN` rules. | 2026-10-07 |
| S6 | `duo_workflow_service/agent_platform/v1/flows/flow_config.py`, `graph_builder.py`, `routers/router.py`, `state/base.py`, `components/**` in ai-assist | The DWS implementation, used to confirm semantics. | 2026-09-28 to 2026-10-07 |
| S7 | `duo_workflow_service/components/tools_registry.py` and `duo_workflow_service/tools/*.py` (ai-assist) | The authoritative tool registry and tool names. | 2026-10-05 |
| S8 | `duo_workflow_service/agent_platform/v1/flows/configs/*/*.yml` (ai-assist) | Real production flows: fix_pipeline 1.0.4, resolve_sast_vulnerability 1.0.3, risk_classification 1.0.0, developer, workplan and others. | up to 2026-10-07 |
| S9 | `.../flows/configs/flow_creator/1.0.0.yml` | GitLab's "Flow Creator" agent. Its prompt lists GitLab's own **hard rules** for custom flows. | 2026-08-28 |
| S10 | https://docs.gitlab.com/user/duo_agent_platform/sessions/ | How a human answers a HumanInputComponent (Approve, Reject, Modify). | 2026-10-07 |
| S11 | https://docs.gitlab.com/user/duo_agent_platform/ai_catalog/#configuration-size-limits and `ee/app/models/ai/catalog/item_version.rb` | Size limits and the requirement that DWS validates every save. | 2026-10-07 |
| S12 | https://docs.gitlab.com/user/duo_agent_platform/agents/tools/ | User-facing tool list, which differs slightly from S7. | 2026-09-30 |
| S13 | https://docs.gitlab.com/user/duo_agent_platform/triggers/ | Trigger types and the human-action rule. | 2026-10-01 |
| S14 | https://docs.gitlab.com/user/duo_agent_platform/flows/execution/ and `.../execution/execution-variables/` and `.../execution/agent-config-yaml/` | CI execution: `agent-config.yml`, environment variables, `id_tokens`. | 2026-07-27 or later |
| S15 | Rails: `ee/app/services/ai/flow_triggers/run_service.rb`, `ee/app/services/ai/catalog/execute_workflow_service.rb`, `ee/app/services/ai/duo_workflows/build_additional_context_service.rb`, `.../additional_context/*_builder.rb`, `ee/app/models/ai/flow_trigger.rb` | Goal construction, granted privileges, context envelopes and event types. | master @ 2026-10-09 |
| S16 | https://gitlab.com/gitlab-com/content-sites/handbook/-/blob/main/content/handbook/customer-experience/professional-services-engineering/education-services/ilt-labs/gitlabdaphandsonlab4.md | GitLab's own hands-on lab. It contains a **known-working custom flow**. | current |
| S17 | https://docs.gitlab.com/api/duo_agent_platform_flows/ | REST API that starts a flow, including custom flows through `ai_catalog_item_consumer_id`. | 2026-10-06 |
| S18 | `doc/user/duo_agent_platform/flows/claude-edit-v1-flow-registry.md` in gitlab-org/gitlab | A docs draft (`ignore_in_report: true`) rewriting v1 for custom-flow authors. It contains a useful "common pitfalls" table. | 2026-09-28 |

---

## 1. Rules that most often break a custom flow

1. **Two validators run on every save.** First the Rails JSON schema `flow_v2.json` checks structure; it is strict and rejects unknown keys. Then Duo Workflow Service runs `ValidateFlowConfig`, which dry-run compiles the graph: it checks component construction, routers, Jinja variable coverage and DeterministicStep tool parameters. Rails refuses to save until DWS validation passes, with the error *"Flow definition must be validated by Duo Workflow Service before saving"* (S3, S11, `server.py`).
2. **`environment: ambient` is the only allowed value.** `chat` and `chat-partial` are rejected (S3, S4).
3. **These keys are forbidden in custom flows** even though the v1 spec has them:
   - top level: `name`, `description`, `product_group`, `response_schemas`
   - AgentComponent: `response_schema_id`, `response_schema_version`, `max_cycles`, `require_tool_approval`, `pre_approved_tools`, `compaction`, `identical_tool_call_limit`, `max_wrap_up_retries`, `enable_web_search`
   - OneOffComponent: `ui_role_as`, `model_tags`, `compaction`
   - prompts: `model`, `params.stop`, `tool_output_security`
   - `flow.inputs`: `version_constraint` and the per-field `optional`
   - routers: the mapping form `condition.input: {from:, optional:}`
   - HumanInputComponent: `interaction_type: external`

   Without response schemas, you **cannot route on structured fields** (`final_answer.<field>`). Route on plain strings instead; see §4.
4. **Every non-optional input must be used in the prompt template, and every template variable must come from an input.** The dry-run validator sets `strict_validation=True`. A missing variable raises `MissingInputVariablesError`; a declared but unused input raises `ExtraInputVariablesError`. Variables injected at runtime are exempt: `history`, `current_date`, `current_time`, `current_timezone` and the model template variables (S6 `components/agent/component.py`, `flows/validation.py`).
5. **`project_id` is never injected automatically.** Any component that calls GitLab API tools must declare `- from: "context:project_id"  as: "project_id"` and use `{{project_id}}` in its prompt. This is Flow Creator "Hard Rule 1" (S9).
6. **Unknown tool names in an Agent or OneOff `toolset` are silently dropped.** They are not a validation error, because `ToolsRegistry.toolset()` skips names it does not know (S7). A typo therefore produces an agent that lacks the tool and never reports it. GitLab's own blog example lists `create_file`, which is not a real tool. DeterministicStepComponent is different: there, an unknown tool or a bad parameter **is** a validation error.
7. **Routers match on `str(value)`, exactly.** A key that does not match goes to `default_route`. If there is no `default_route`, the flow raises `KeyError` (S6 `routers/router.py`). Always include `"default_route"`.
8. **Give every component exactly one outgoing router entry** (S9). Loops are allowed; see §4.
9. **`HumanInputComponent.sends_response_to` must name a component that has already run.** Otherwise the run crashes with `KeyError('<component>')` (S9, S18, confirmed in `human_input/nodes/fetch_node.py`). Both `ui_log_events` are mandatory: `on_user_input_prompt` and `on_user_response`.
10. **Inline prompts must carry `prompt_id`, `name`, `unit_primitives` (use `[]`) and `prompt_template`** (Rails required list). Omit `prompt_version` so the inline prompt is used.
11. **Prompts are Jinja2.** A literal `{{ }}` in a prompt that is not an input variable breaks loading with `NoneType: None`. Wrap literals in `{% raw %}…{% endraw %}` (S2 contribution guidelines).
12. **The YAML may be at most 40 KiB** (S11).
13. **A flow or service account cannot trigger a flow.** Only a human action fires triggers (S13). The REST API (S17) and the `start_flow` tool are separate paths; see §9.

---

## 2. Top-level keys

The example below shows every top-level key a custom flow can use:

```yaml
version: "v1"                 # required. const "v1"
environment: ambient          # required. custom flows: only "ambient"
coding_environment: full      # optional (GitLab 19.3+). "full" (default) | "none"
components: []                # required, minItems 1
routers: []                   # required (array of Router)
flow:                         # required
  entry_point: "first_component"   # pattern ^[a-zA-Z0-9_]+$
  inputs: []                  # optional: additional-context categories (see §5.3)
prompts: []                   # optional in Rails schema; needed for any inline prompt
include: []                   # optional: AI Catalog agent references (see §2.2)
```

| Key | v1 spec (S1) | Custom flow, Rails `flow_v2.json` (S3) | Notes |
|---|---|---|---|
| `version` | required, `"v1"` | required, `const: "v1"` | |
| `environment` | `ambient` \| `chat` \| `chat-partial` | required, enum `[ambient]` | ambient flows get **only** the tools listed in YAML. MCP tools are auto-injected only for `chat` and `chat-partial` (S6 `flow_config.py`, `should_auto_inject_mcp_tools`). |
| `coding_environment` | not in the v1 doc | optional, enum `full`, `none` | `none` skips the repository clone, setup scripts and cache. File tools then have nothing to act on, although `run_command` can still clone (S4). Use `none` for API-only flows. |
| `components` | required | required, `minItems: 1` | see §3 |
| `routers` | required | required | see §4 |
| `flow` | required | required, `additionalProperties: false`, keys `entry_point`, `inputs` | `entry_point` must name a component, not `end` |
| `prompts` | listed as required in the doc, but `Optional` in code | optional array of LocalPrompt | see §3.8 |
| `response_schemas` | optional, for inline JSON-schema outputs | **rejected** | Custom flows cannot use structured output. |
| `include` | catalog items: `workspace` / `agent_template` or `ai-catalog` / `agent` | only `{source: "ai-catalog", item_type: "agent", item_id: "<digits>", version: "x.y.z"}`, all four required | v1.md says "Nothing is attached yet" for `ai-catalog/agent` (ai-assist#2870). The reference is validated but the agent does not run, so do not rely on it. |
| `name`, `description`, `product_group` | optional | **rejected** | Use the UI Display name and Description fields instead. |
| `yaml_definition` | n/a | required by the schema, but **Rails fills it in** from your YAML source | You never write it. |

### 2.1 `coding_environment` (S4, S3)
- `full` is the default when the key is absent. It provides a blobless clone, setup scripts, git hooks and the dependency cache.
- `none` sets `GIT_STRATEGY: none` in the CI job (Rails `start_workflow_service.rb`) and skips the cache. Any other value fails schema validation.

### 2.2 `include` (custom flows)
Example of a schema-valid entry:
```yaml
include:
  - source: "ai-catalog"
    item_type: "agent"
    item_id: "123"
    version: "1.0.0"
```
A component claims the entry by repeating it inside its `subagents:`. Per S1, attaching the resolved agent is not implemented yet. **Treat this as non-functional for the hackathon.**

---

## 3. Components

The Rails discriminator allows exactly four `type` values: `AgentComponent`, `DeterministicStepComponent`, `OneOffComponent` and `HumanInputComponent`. The built-ins `end` and `abort` need no declaration. Experimental-only features such as `for_each` fan-out do **not** exist in v1.

The VS Code flow builder labels map to these types: **Agent** is AgentComponent, **Tool** is DeterministicStepComponent, **AI Task** is OneOffComponent, and **Human Input** is HumanInputComponent (S5).

### 3.1 Common: `name` and `inputs`

- `name` must match `^[a-zA-Z0-9_]+$` (S3). It must not contain `:` or `.`. Names must be unique; duplicates raise `Duplicate component name`.
- `inputs` is a list. Each item is either a string or a mapping. In the Rails `InputMapping`, `from` and `as` are **required**, and `literal` and `optional` are optional booleans:

```yaml
inputs:
  - "context:goal"                                  # string form -> template var "goal"
  - from: "context:project_id"                      # mapping form
    as: "project_id"
  - from: "context:previous_agent.final_answer"
    as: "prev"
  - from: "context:inputs.agent_platform_resource_context.merge_request_id"
    as: "mr_iid"
    optional: true                                  # missing path -> None instead of KeyError
  - from: "riskgate::low"                           # literal value, not a state path
    as: "add_labels"
    literal: true                                   # 'as' is mandatory with literal
```

- **Path syntax** is `target:sub.key.path`. Valid targets are the FlowState keys `context`, `status`, `conversation_history`, `ui_chat_log` and `agent_context_limits`. Routers accept only `context` and `status`. DeterministicStepComponent accepts only `context` and `conversation_history`.
- **Template variable name**: `as` wins if present; otherwise the last subkey is used (for example `context:inputs.x.merge_request_id` becomes `merge_request_id`); otherwise the bare target is used (for example `status`) (S6 `IOKey.template_variable_name`).
- A missing non-optional path raises `KeyError: Missing required input ...` at run time.
- The default `inputs` is `["context:goal"]` for Agent and OneOff components, and `[]` for DeterministicStep and HumanInput components.
- Literal values are strings. Pydantic converts them into the tool's types: `"true"` becomes a bool and `"42"` becomes an int. Production fix_pipeline uses `from: "true" / as: "exclude_allow_failure" / literal: true`.

### 3.2 AgentComponent (multi-turn ReAct agent)

The agent runs an LLM-and-tools loop. It **finishes when the LLM replies with text and no tool calls**, and that text becomes `final_answer`. Without a response schema, the text is stored verbatim (S6 `final_response_node.py` → `_extract_text_response`).

| Field | v1 (S1) | Custom flow (S3) | Default / notes |
|---|---|---|---|
| `name` | required | required | |
| `type` | `AgentComponent` | required | |
| `prompt_id` | required | required | Points to an inline prompt (when `prompt_version` is omitted or null) or to an AIGW registry prompt. |
| `prompt_version` | optional semver constraint | string `^[~^]?\d+\.\d+\.\d+...` or null | Omit it for inline prompts. |
| `inputs` | optional | optional | `["context:goal"]` |
| `toolset` | list of strings or `{tool: {option: value}}` | same; option values must be flat (scalars, flat arrays, flat objects) | see §6 |
| `description` | optional; required for sub-agents | allowed | |
| `subagents` | `[{name: <AgentComponent>}]` turns on Supervisor Mode | allowed (`{name}` or CatalogReference) | The supervisor gets the `delegate_task` and `final_response_tool` tools. |
| `max_delegations` | int ≥ 1 | allowed | Supervisor only. |
| `model_tags` | str or list | array of strings | Picks a model by tag; falls back to the feature default. **UNVERIFIED** which tags custom flows map. |
| `model_size_preference` | deprecated | enum `small`, `large` | Maps to `model_tags`. |
| `ui_log_events` | `on_agent_final_answer`, `on_agent_reasoning`, `on_tool_execution_success`, `on_tool_execution_failed` | enum `on_agent_final_answer`, `on_tool_execution_success`, `on_tool_execution_failed`, `on_delegation`, `on_delegation_returns`; **`on_agent_reasoning` is not allowed** | Default `[]` shows nothing in the session UI. |
| `ui_role_as` | `agent` \| `tool` | allowed | `agent` |
| `max_cycles` | int or `{threshold, iteration_warning_offset}`, default 280 | **rejected** | The default of 280 applies. This is a soft limit followed by a wrap-up instruction. |
| `max_wrap_up_retries` (3), `identical_tool_call_limit` (0 or ≥3), `compaction`, `enable_web_search` | optional | **rejected** | |
| `response_schema_id`, `response_schema_version` | optional | **rejected** | |
| `require_tool_approval`, `pre_approved_tools` | optional | **rejected** | Custom flows run with every privilege **pre-approved** (Rails `ExecuteWorkflowService::AGENT_PRIVILEGES` is used for both lists), so tools never pause for approval. |

**Outputs** (S1):
- `context:<name>.final_answer`, a string for custom flows.
- `conversation_history:<name>`.
- `status`.
- `context:<name>.cycle_count`, which is internal.

**Graph limits:** the whole flow is capped at `RECURSION_LIMIT` = 600 graph-node transitions, and each agent cycle uses 2 of them (S1).

**Tool options**, which force argument values regardless of what the LLM sends:
```yaml
toolset:
  - "get_merge_request"
  - "create_merge_request_note":
      "internal": true
```
Option keys are validated against the tool's input schema at initialization; an unknown key raises `ValueError`.

**Supervisor mode, minimal example:**
```yaml
- name: "developer"
  type: AgentComponent
  description: "Implements code changes."     # required for sub-agents
  prompt_id: "developer_prompt"
  toolset: ["read_file", "edit_file"]
- name: "supervisor"
  type: AgentComponent
  prompt_id: "supervisor_prompt"
  subagents:
    - name: "developer"
  max_delegations: 10
  toolset: ["get_issue"]
```
A sub-agent is removed from the top-level graph. Do not route to it or from it.

### 3.3 OneOffComponent ("AI Task")

The LLM generates tool calls in a single round. They run, failures are retried up to `max_correction_attempts`, and the component exits. The LLM never sees results and then plans more calls.

| Field | v1 | Custom flow | Default |
|---|---|---|---|
| `name`, `type`, `prompt_id`, `toolset` | required | required; `toolset` `minItems: 1` | |
| `prompt_version` | optional | allowed | inline when omitted |
| `inputs` | optional | allowed | `["context:goal"]` |
| `max_correction_attempts` | optional | int ≥ 0 | 3 |
| `ui_log_events` | `on_tool_call_input`, `on_tool_execution_success`, `on_tool_execution_failed`, `on_agent_reasoning` | enum of the first three only | |
| `model_tags`, `compaction` | optional | **rejected** (not in the schema) | |
| `ui_role_as` | n/a | **rejected** (S4) | |

**Outputs:**
- `context:<name>.tool_calls`
- `context:<name>.tool_responses`
- `context:<name>.execution_result`, which is `"success"` or `"failed"`
- `conversation_history:<name>`

Route on `execution_result`:
```yaml
- from: "file_issue"
  condition:
    input: "context:file_issue.execution_result"
    routes:
      "success": "end"
      "failed": "abort"
      "default_route": "abort"
```

### 3.4 DeterministicStepComponent ("Tool", no LLM)

Runs **one** tool. Each input's template variable name (its `as`) **is the tool parameter name**.

| Field | v1 | Custom flow | Notes |
|---|---|---|---|
| `name`, `type`, `tool_name` | required | required | |
| `inputs` | optional | allowed | The alias must equal a parameter of the tool's `args_schema`. |
| `toolset` | optional | array of **strings only** | Defaults to `[tool_name]`. |
| `ui_log_events` | `on_tool_execution_success`, `on_tool_execution_failed` | same | |
| `ui_role_as` | `"tool"` | Rails allows `agent` or `tool` | **DWS only accepts `tool`** (`Literal["tool"]`), so leave it unset. |

**Validation at save time** (S6 `deterministic_step/validation.py`):
- Every required parameter must be supplied, otherwise `Missing required parameters: [...]`.
- No unknown parameters, otherwise `Unknown parameters: [...]. Valid parameters are: [...]`.
- If the tool has been superseded, the old schema is tried too. For `run_command`, the `{program, args}` form of the older `RunCommand` and the `{command}` form of `ShellCommand` are both accepted.

**Outputs:**
- `context:<name>.tool_responses`, the raw tool result string
- `context:<name>.error`
- `context:<name>.execution_result`, `"success"` or `"failed"`

> **Important (S8, resolve_sast_vulnerability 1.0.3, router comments):** `execution_result` is
> `"success"` for any shell command that exits non-zero without raising. To branch on a shell
> result, route on `tool_responses`. Its value is the executor envelope `"Exit code: <N>\n<stdout>"`,
> so print the route key with `printf`, which adds no trailing newline. Production example:

```yaml
- name: "validate_fix_has_changes"
  type: DeterministicStepComponent
  tool_name: "run_command"
  inputs:
    - from: "git status --porcelain 2>/dev/null | grep -q . && printf proceed || printf no_changes"
      as: "command"
      literal: true
  toolset: ["run_command"]
...
- from: "validate_fix_has_changes"
  condition:
    input: "context:validate_fix_has_changes.tool_responses"
    routes:
      "Exit code: 0\nproceed": "commit_changes"
      "default_route": "end"
```
The older form, also used in production fix_pipeline 1.0.4, passes `program` and `args`:
```yaml
inputs:
  - from: "git"
    as: "program"
    literal: true
  - from: "fetch origin"
    as: "args"
    literal: true
```

**This is the most robust way to make a deterministic decision inside a custom flow.** A script computes the answer and the router switches on its exact output. RiskGate uses it in Example B.

### 3.5 HumanInputComponent (approval or input gate)

| Field | v1 | Custom flow | Notes |
|---|---|---|---|
| `name`, `type` | required | required | |
| `sends_response_to` | required | required, `^[a-zA-Z0-9_]+$` | Must be a component **that has already run**. The human's message is appended to its `conversation_history`. |
| `message_template` | required (Jinja2) | required | Rendered with this component's `inputs`. |
| `inputs` | optional | allowed | Variables for `message_template`. |
| `interaction_type` | `approval` (default) \| `input` \| `external` | enum `approval`, `input` | `approval` shows Approve, Reject and Modify buttons. `input` shows a text box. |
| `ui_log_events` | both required | enum of the two | **Both** must be listed, otherwise DWS raises `ValueError: ui_log_events must include ...`. |

**Outputs:**
- `context:<name>.approval`: `"approve"`, `"reject"` or `"modify"`. For a plain RESPONSE (an `input` gate) this key is **not set**.
- `conversation_history:<sends_response_to>`, which receives the human's message.
- `status`.

**How the human answers (S10, S6):**
1. The flow pauses and the session status becomes `input_required`.
2. GitLab creates a To-Do item ("Duo Workflow approval required") and sends an email with a link.
3. The human opens the GitLab Duo sidebar, goes to **Sessions**, selects the session and chooses **Approve**, **Reject** or **Modify** (Modify includes a feedback text).
4. Approve sets `approval = "approve"` and adds nothing to history.
5. Reject sets `"reject"` and also appends *"User rejected this action..."* to the target agent's history.
6. Modify sets `"modify"` and appends the feedback text as a HumanMessage.

The docs say Reject "stop[s] the flow execution immediately", but in code it is simply routed. Route `reject` explicitly anyway.

**Router rules for approval gates (S9 Hard Rule 3):**
- Use a conditional router.
- Handle `approve`, `modify` and `reject`, plus `default_route`.
- Route `modify` back to the agent that produced the output; this is a loop.
- An `input` gate has no `.approval` key, so give it a simple `to:` router. A conditional router on `.approval` would raise `KeyError`, and custom flows cannot use the mapping form with `optional: true`.

```yaml
- name: "approval_gate"
  type: HumanInputComponent
  sends_response_to: "semantic_review"     # already ran
  interaction_type: "approval"
  message_template: "Risk tier is HIGH. Review:\n{{ review }}\nApprove to continue."
  inputs:
    - from: "context:semantic_review.final_answer"
      as: "review"
  ui_log_events: ["on_user_input_prompt", "on_user_response"]
...
- from: "approval_gate"
  condition:
    input: "context:approval_gate.approval"
    routes:
      "approve": "label_high_approved"
      "modify": "semantic_review"
      "reject": "label_blocked"
      "default_route": "label_blocked"
```

### 3.6 Built-ins `end` and `abort`
`end` sets the status to `COMPLETED`. `abort` sets it to `ERROR`. Both are seeded in every v1 graph, so routers can target them without declaring them (S6 `_seed_terminal_components`).

### 3.7 Not available
- `for_each` fan-out exists only in the experimental registry.
- `chat` environments and their auto-injected MCP tools.
- Response schemas.
- Per-agent tool approval.
- `max_cycles` tuning.

### 3.8 `prompts` block (inline prompts)

Each entry follows the Rails `LocalPrompt` schema (`additionalProperties: false`):
```yaml
prompts:
  - prompt_id: "my_prompt"            # required; referenced by component.prompt_id
    name: "My prompt"                 # required
    unit_primitives: []               # required (GitLab's own flows use [duo_agent_platform]; [] works, S16)
    prompt_template:                  # required; keys: system, user, placeholder
      system: |
        ...Jinja2...
      user: |
        Project ID: {{project_id}}
        ...
      placeholder: history            # optional, enum ["history"]; DWS auto-adds it anyway
    params:                           # optional; keys: timeout (int >= 1), vertex_location
      timeout: 180
```

- **Templating:** Jinja2, rendered by `ai_gateway/prompts` (`jinja2_formatter`). Filters work; for example GitLab's risk_classification flow uses `{{domains | tojson(indent=2)}}`. Conditionals also work: `{% if var %}...{% endif %}`.
- **Variables available without declaring inputs:** `history`, `current_date`, `current_time`, `current_timezone` and the model template variables (S6 `RUNTIME_INJECTED_VARS`). Everything else must come from `inputs`.
- **The system prompt is rendered on every LLM call** together with the current inputs and the agent's history. When an agent is re-entered through a loop, it continues its existing history.
- **Always state a stopping condition** (S9 Hard Rule 4), for example *"When X is done your final answer is Y. No further steps are needed."*
- The deprecated `model:` field, `params.stop` and `tool_output_security` are rejected in custom flows.
- File-based registry prompts are reached by setting `prompt_version`, which loads `ai/features/<..>/prompts` or `ai_gateway/prompts/definitions`. Rails allows it, but it is **UNVERIFIED** whether GitLab.com resolves arbitrary registry prompt ids for custom flows. Use inline prompts.

---

## 4. Routers

Rails `Router` has `additionalProperties: false`, requires `from`, and requires **exactly one of** `to` or `condition` (`oneOf`).

```yaml
routers:
  # unconditional
  - from: "a"
    to: "b"            # or "end" / "abort"

  # conditional
  - from: "b"
    condition:
      input: "context:b.final_answer"     # custom flows: STRING only (targets context:* or status)
      routes:
        "low": "auto_path"
        "medium": "supervised_path"
        "high": "assisted_path"
        "default_route": "assisted_path"  # fallback; reserved key name
```

Semantics, from S6 `routers/router.py` and `graph_builder.py`:
- The router evaluates `route_value = str(value_from_state(input))` and looks it up in `routes` with an **exact, case-sensitive string match**. Booleans become `"True"` and `"False"`, and `None` becomes `"None"`. Quote every key in YAML, so write `"true"` and not bare `true`.
- No match leads to `routes["default_route"]`. If that is missing, the run raises `KeyError`.
- A missing input path raises `KeyError`. Optional router inputs exist (`input: {from: ..., optional: true}`, used in fix_pipeline 1.0.4), but they are **forbidden in custom flows**, where `input` must be a string.
- Any component name, or `end` / `abort`, is a valid target.
- **Loops are allowed**, both in code and in production. developer/2.0.0-goal routes `developer_agent → user_input → developer_agent`, and the HITL `modify` route goes back to the producing agent. The only hard bound is the 600-node recursion limit.
- Many components may route into the same component (fan-in). Each component should have exactly one outgoing router (S9). Fan-out to parallel branches is not possible in v1.
- Routing decisions are logged and counted, with the `WORKFLOW_ROUTE_DECISION` event and the `is_default_route` flag.

**Which values can you route on in a custom flow?**

| Source | Value | Robustness |
|---|---|---|
| `context:<oneoff or deterministic>.execution_result` | `"success"` / `"failed"` | Good. For shell commands, failure means "raised", not "non-zero exit". |
| `context:<deterministic run_command>.tool_responses` | `"Exit code: N\n<stdout>"` | **Best for deterministic logic.** Print the exact key with `printf`. |
| `context:<human_input>.approval` | `"approve"`, `"reject"`, `"modify"` | Good, for approval gates only. |
| `context:<agent>.final_answer` | the LLM's last text, verbatim and not trimmed | Fragile. You need a strict prompt ("reply with exactly one word") and a safe `default_route`. |
| `status` | workflow status string | rarely useful |

---

## 5. State and context: what a component can read

### 5.1 Keys set at flow start (S6 `flows/base.py` → `get_workflow_state`)
| Path | Value |
|---|---|
| `context:goal` | Depends on the trigger; see §5.2. |
| `context:project_id` | Numeric project id. |
| `context:project_http_url_to_repo` | HTTPS clone URL. |
| `context:project_default_branch` | Default branch. |
| `context:namespace` | Namespace. |
| `context:current_date` | `YYYY-MM-DD` |
| `context:workflow_id` | Session id. |
| `context:session_url` | URL of the session page. |
| `context:gitlab_instance_type`, `context:gitlab_instance_url`, `context:gitlab_instance_version` | Instance info. |
| `context:inputs.<category>.<field>` | Additional context envelopes **declared in `flow.inputs`**. Undeclared categories are skipped with a warning. |
| `context:inputs.os_information`, `.shell_information`, `.agent_user_environment`, `.user_rule` (AGENTS.md), `.workspace_agent_skills` | Executor-supplied; no declaration needed. Read them with `optional: true`. |
| `context:<component>.<output>` | Outputs of components that have already run. |

### 5.2 `context:goal` by trigger (S4, S15)
| Trigger | Goal value |
|---|---|
| Mention | `Input: <comment text>\nContext: {<Issue or MergeRequest> IID: <iid>}` |
| Assign / Assign reviewer | The IID only, for example `"10"`. |
| Pipeline events | The full pipeline webhook payload as JSON. |
| Merge request (approved, created, marked ready, merge conflict), Work item (created, status changed) | **UNVERIFIED** and not documented. The Rails code passes the trigger `input` through unchanged (`event_derived_goal`). **Use `agent_platform_resource_context` instead** (§5.3). |
| REST API (S17) | The `goal` you send. |

A goal can be at most 65,536 characters (Rails `Workflow::GOAL_MAX_LENGTH`).

### 5.3 Additional-context envelopes GitLab sends (S15), and how to declare them

Rails `BuildAdditionalContextService` sends these categories. A category becomes visible only if `flow.inputs` declares it:

| Category | Version | Fields (all strings) |
|---|---|---|
| `agent_platform_standard_context` | 1.1.0 | `workload_branch`, `primary_branch`, `session_owner_id`, `session_owner_username`, `service_account_name`, `session_url` |
| `agent_platform_resource_context` | 1.1.0 | `resource_type`, `resource_id`, `resource_web_url`, `pipeline_id`, `pipeline_web_url`, `pipeline_source_branch`, `merge_request_id` (an IID), `merge_request_diff_sha`, `merge_request_web_url`, `work_item_id`, `work_item_web_url`. All keys are always present and default to `""`. Sent when the trigger has a resource (MR, issue or pipeline). |
| `agent_platform_trigger_context` | 1.0.0 | `event_type`, `triggering_conversation` (mention only). The envelope is omitted when it would be empty. |
| `merge_request` (legacy, pipeline triggers) | 1.0.0 | `url` (`""` when there is no MR), `author_id` (only when there is an MR) |
| `pipeline` (legacy, pipeline triggers) | 1.0.0 | `source_branch`, `source` |
| any caller category | | Through the REST API `additional_context` (S17). Reserved `agent_platform_*` categories are overwritten by GitLab. |

The **custom-flow** declaration syntax is strict: Rails `FlowInputField` allows only `type`, `format` and `description`, so there is **no `optional`** and **no `version_constraint`**. That means:
- Every declared field is **required** in the envelope.
- The implicit constraint is `^1.0.0`.

```yaml
flow:
  entry_point: "reset_run_dir"
  inputs:
    - category: agent_platform_resource_context
      input_schema:
        merge_request_id:
          type: string
          description: IID of the merge request
        merge_request_web_url:
          type: string
          format: uri
          description: MR URL
        merge_request_diff_sha:
          type: string
          description: Head diff SHA
```

- Declare only fields that are **always** present. The resource context always has all of its keys.
- Do not declare `triggering_conversation` or `author_id` unless every trigger supplies them; a missing required field fails flow setup with `ValueError`.
- If a whole category may be absent, for example when the flow is also started by a mention or by the API, read it with `optional: true` in the component `inputs`.

---

## 6. Tools

### 6.1 What a custom flow is granted
Rails `Ai::Catalog::ExecuteWorkflowService::AGENT_PRIVILEGES` grants every custom flow these privileges, **all pre-approved**: `read_write_files`, `read_only_gitlab`, `read_write_gitlab`, `run_commands`, `use_git`, `run_mcp_tools` and `start_flows`. Every tool below can therefore be listed in a custom-flow `toolset`.

Some tools are added only when the executor client reports a capability:

| Tool name | Capability or condition |
|---|---|
| `run_command` (ShellCommand, `command` form) | `shell_command`; it supersedes the `program`/`args` form |
| `grep` (literal variant) | `grep_fixed_strings` |
| `read_file` (chunked variant) | `read_file_chunked` |
| `gitlab_blob_search` (advanced variant) | `advanced_search` |
| `notify_me_when` | `schedule_notification` |
| `web_search` | `web_search` plus a feature flag |

### 6.2 Complete tool-name list (S7 `tools_registry.py` with `duo_workflow_service/tools/*.py`, plus feature tools)

**File and workspace tools** (privilege `read_write_files`; they need a checkout, so `coding_environment: full`):
- `read_file`, `read_files`, `create_file_with_contents` (params `file_path`, `contents`; the file **must not already exist**), `edit_file` (`file_path`, `old_str`, `new_str`)
- `list_dir`, `find_files` (`name_pattern`), `grep`, `mkdir` (`directory_path`)
- `extract_lines_from_text`, `run_tests`, `finalize_code_review_findings`
- `bl_collect_and_flatten`, `bl_dedup_findings`, `bl_discover_and_cluster`, `bl_prioritize_and_cap`, `bl_write_sast_report`

**Commands:**
- `run_command`. With the `shell_command` capability it takes `command` and `timeout`; the older form takes `program`, `args` and `timeout`. The default timeout is 120 s.
- `run_git_command` (privilege `use_git`; deprecated, use `run_command`)

**GitLab read-only** (`read_only_gitlab`):
- Merge requests: `get_merge_request`, `list_merge_request_diffs`, `list_all_merge_request_notes`, `list_mr_discussions`, `build_review_merge_request_context` (params `project_id`, `merge_request_iid`, `only_diffs`, `lightweight`, `include_diff_links`)
- Issues and work items: `get_issue`, `list_issues`, `list_issue_notes`, `get_issue_note`, `get_work_item`, `list_work_items`, `get_work_item_notes`, `get_work_item_statuses`
- Epics: `get_epic`, `list_epics`, `list_epic_notes`
- Pipelines and jobs: `get_pipeline_failing_jobs` (`url` or `project_id` + `merge_request_iid`, `exclude_allow_failure`), `get_downstream_pipelines`, `get_failing_bridge_jobs`, `get_job_logs` (`project_id`, `job_id`, `byte_offset`, `byte_limit`)
- Repository and commits: `get_project`, `get_repository_file`, `get_repository_files`, `list_repository_tree`, `get_commit`, `list_commits`, `get_commit_diff`, `get_commit_comments`
- Search: `gitlab_group_project_search`, `gitlab_issue_search`, `gitlab_merge_request_search`, `gitlab_milestone_search`, `gitlab__user_search` (note the double underscore), `gitlab_blob_search`, `gitlab_commit_search`, `gitlab_wiki_blob_search`, `gitlab_note_search`, `gitlab_documentation_search`
- Security: `list_vulnerabilities`, `get_vulnerability_details`, `evaluate_vuln_fp_status`, `resolve_vulnerability_target_branch`, `get_security_finding_details`, `list_security_findings`, `ascp_list_scans`, `ascp_list_components`
- Audit: `list_instance_audit_events`, `list_group_audit_events`, `list_project_audit_events`
- Other: `get_current_user`, `get_session_context`, `get_wiki_page`, `ci_linter`, `fetch_glql_schema`, `get_glql_schema`, `run_glql_query` (the last two are feature tools from `ai/features/insights/analytics_agent`)
- `gitlab_api_get`: any `GET` under `/api/v4/`, with `endpoint` and `params`.
- `gitlab_graphql`: queries only; mutations and subscriptions are blocked.

**GitLab write** (`read_write_gitlab`, which also includes all read-only tools):
- Issues and work items: `create_issue`, `update_issue` (`add_labels`, `remove_labels`, `state_event`, …), `create_issue_note` (`body`, `internal`), `create_work_item`, `update_work_item`, `create_work_item_note`
- Merge requests:
  - `create_merge_request` (`source_branch`, `target_branch`, `title`, `description`, `labels`, `assignee_ids`, `reviewer_ids`, `squash`, `remove_source_branch`)
  - `update_merge_request` (`title`, `description`, `labels`, `add_labels`, `remove_labels`, `state_event` to close, `target_branch`, `reviewer_ids`, `assignee_ids`, `milestone_id`, `squash`, `discussion_locked`, `allow_collaboration`, `remove_source_branch`)
  - `add_merge_request_reviewers`, `post_suggested_reviewers`
  - `create_merge_request_note` (`body`, `internal` default false), `create_merge_request_diff_note`
  - `reply_to_discussion`, `set_discussion_resolved`, `submit_mr_review`
- Code review: `post_duo_code_review`, `post_duo_code_review_findings`
- Branches and commits: `create_branch` (`branch`, `ref`), `create_commit` (`branch`, `start_branch`, `commit_message`, `actions[{action, file_path, content, ...}]`)
- Epics: `create_epic`, `update_epic`
- Vulnerabilities: `dismiss_vulnerability`, `confirm_vulnerability`, `revert_to_detected_vulnerability`, `update_vulnerability_severity`, `create_vulnerability_issue`, `link_vulnerability_to_issue`, `link_vulnerability_to_merge_request`, `post_sast_fp_analysis_to_gitlab`, `post_secret_fp_analysis_to_gitlab`
- ASCP: `ascp_create_scan`, `ascp_create_component`, `ascp_create_security_context`
- `submit_merge_request_risk_classification` (see §9)
- Forms: `update_form_fields`, `update_form_permissions`, `set_form_permissions`

**Planner and internal tools** (always present, exempt from configuration): `create_plan`, `add_new_task`, `remove_task`, `update_task_description`, `get_plan`, `set_task_status`, `todo_write`, `clarification_question`, `render_ui`. No-op output tools: `handover_tool`, `request_user_clarification_tool`.

**Other:**
- `start_flow` (privilege `start_flows`). It starts a foundational flow (`developer`, `fix_pipeline`, `code_review`, `sast_fp_detection`, `resolve_sast_vulnerability`, `secrets_fp_detection`) or `catalog_flow` with an `ai_catalog_item_consumer_id`. Whether a custom flow's composite-identity token may call it is **UNVERIFIED**.
- `notify_me_when`, `web_search`: capability-gated.
- MCP tools: see §6.4.

### 6.3 Mismatches and gaps to know about
- **There is no tool that merges an MR, approves an MR, creates a pipeline, plays a manual job, creates a release, or toggles a feature flag.** `gitlab_api_get` and `gitlab_graphql` are read-only.
  - For those actions use `run_command` with `curl` or `glab` and `$GITLAB_TOKEN`, sent as `Authorization: Bearer` (S5).
  - The token has the `ai_workflows` scope. It can reach these APIs: Projects, Search, CI Pipelines, CI Jobs, Job Artifacts, Deployments, Merge Requests, Epics, Issues, Notes, Usage Data and Metadata (docs `editor_extensions/software_development.md#apis-that-the-flow-has-access-to`).
  - Releases, Environments, Feature Flags and MR Approvals are **not listed**, so whether they work is **UNVERIFIED**. Plan those actions to run as CI jobs instead.
- `get_pipeline_errors` and `get_epic_note` appear in the docs tool table (S12) but **do not exist in the DWS registry** (S7). Use `get_pipeline_failing_jobs` plus `get_job_logs`. A listed but non-existent tool is silently dropped.
- **Custom CI/CD variables are NOT available** in flow jobs (S14). Supply secrets through `.gitlab/duo/agent-config.yml` `id_tokens` (OIDC, GitLab 19.2+), for example for GCP Workload Identity Federation. Available variables include:
  - `GITLAB_TOKEN`, `GITLAB_BASE_URL`, `GITLAB_PROJECT_PATH`
  - `DUO_WORKFLOW_PROJECT_ID`, `DUO_WORKFLOW_GOAL`
  - `CI_PROJECT_ID`, `CI_JOB_TOKEN`
  - **not** `CI_SERVER_URL`, `CI_COMMIT_SHA` or `CI_API_V4_URL`

### 6.4 MCP in custom flows (relevant to the "MCP clients" rule)
- In `ambient` flows, MCP tools are **not** auto-injected. A flow would have to list them in `toolset` by their sanitized `llm_name` (pattern `[a-zA-Z0-9_-]`, at most 128 characters; S7 `mcp_tools.py`). Names that collide with GitLab tool names are dropped.
- **UNVERIFIED:** how the CI executor of a custom flow obtains an MCP server list, and therefore what the `llm_name` would be.
- On GitLab.com, the AI Catalog's MCP servers are an **experiment**. They are limited to vetted servers (Linear, Atlassian, Context7; "arbitrary URLs are not allowed") and are attached to **custom agents**, not flows (`doc/user/gitlab_duo/model_context_protocol/ai_catalog_mcp_servers.md`).
- **Implication for RiskGate:** a Google Cloud Monitoring MCP server most likely has to run as a client inside `run_command`, for example a small Python MCP client script talking to your own MCP server, or through an external agent. Do not count on a native `toolset` entry.

---

## 7. Size limits and other limits

| Limit | Value | Source |
|---|---|---|
| Flow YAML (as written) | **40 KiB**. The error reads "YAML is too large. Maximum size is …" | S11 docs; `item_version.rb` `YAML_DEFINITION_SIZE_LIMIT = DEFINITION_SIZE_LIMIT / 2` |
| Stored definition JSON | 80 KiB | `item_version.rb` `DEFINITION_SIZE_LIMIT` |
| Catalog item version string | `^\d+\.\d+\.\d+$`, at most 50 characters, immutable once released | `item_version.rb` |
| Goal | 65,536 characters, 127 KB | Rails `Workflow` |
| Graph | 600 node transitions per run; agent default `max_cycles` 280 (soft) | S1 |
| Tool output | Automatically truncated | S2 → `adding_new_tool.md` |
| Workspace agents (not for custom flows) | 10 per request | S1 |

Version pinning: projects that enable a flow pin a version. **The managing project always uses the latest version** (S11).

---

## 8. Complete example YAMLs (checked against `flow_v2.json` and the DWS rules)

All three examples use only fields allowed by S3. Every non-optional input is used in its template, every component has exactly one outgoing router, and every conditional router has a `default_route`.

**Checks run locally on 2026-10-09:**
- Each YAML block was parsed with PyYAML and validated with `jsonschema` Draft7 against the downloaded `flow_v2.json`, with `yaml_definition` injected as Rails does. All three returned **0 errors**.
- A script confirmed that router targets exist, that each component has exactly one outgoing router, that every conditional router has a `default_route`, and that prompt variables match the inputs (none missing, none extra).
- Route keys such as `"Exit code: 0\nlow"` parse to a real newline.
- **Not run:** DWS `ValidateFlowConfig` and a live GitLab session. Paste each flow into AI > Flows to get the DWS verdict.

### Example A: simple. Trigger: **Assign reviewer** (goal = MR IID)

```yaml
version: "v1"
environment: ambient
coding_environment: none          # API-only, no checkout needed

components:
  - name: "fetch_mr"
    type: DeterministicStepComponent
    tool_name: "get_merge_request"
    inputs:
      - from: "context:project_id"
        as: "project_id"
      - from: "context:goal"            # "Assign reviewer" -> goal is the MR IID
        as: "merge_request_iid"
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  - name: "summarize_mr"
    type: AgentComponent
    prompt_id: "riskgate_mr_summary"
    inputs:
      - from: "context:project_id"
        as: "project_id"
      - from: "context:goal"
        as: "mr_iid"
      - from: "context:fetch_mr.tool_responses"
        as: "mr_data"
    toolset:
      - "list_merge_request_diffs"
      - "create_merge_request_note":
          "internal": false
    ui_log_events:
      - "on_agent_final_answer"
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

prompts:
  - prompt_id: "riskgate_mr_summary"
    name: "RiskGate MR summary"
    unit_primitives: []
    prompt_template:
      system: |
        You are RiskGate, a release-risk reviewer for GitLab merge requests.
        1. Call list_merge_request_diffs for the merge request given below.
        2. Post exactly one merge request note with create_merge_request_note containing:
           a 3-bullet change summary, the riskiest file, and a one-line rollback hint.
        When the note is posted, your final answer is the single word: done.
        No further steps are needed after that.
      user: |
        Project ID: {{project_id}}
        Merge request IID: {{mr_iid}}
        Merge request metadata (JSON):
        {{mr_data}}
      placeholder: history
    params:
      timeout: 180

routers:
  - from: "fetch_mr"
    to: "summarize_mr"
  - from: "summarize_mr"
    to: "end"

flow:
  entry_point: "fetch_mr"
```

### Example B: the RiskGate gate, with multiple components, a conditional router, a loop and a HITL gate
Trigger: **Merge request → Created**, or **Assign reviewer**. Any trigger whose resource is the MR works, because the flow reads `agent_platform_resource_context` and not the goal.

The repository must contain these files (they are RiskGate's own files, not GitLab files):
- `.riskgate/policy.yml`
- `.riskgate/score.py`, which reads the verdict plus hard signals from the API and writes `low`, `medium` or `high` to `--out` **with no trailing newline**
- `.gitlab/duo/agent-config.yml` with an image that has `python3`

```yaml
version: "v1"
environment: ambient
coding_environment: full           # needs .riskgate/* from the checkout

components:
  # 1. Deterministic: fresh scratch dir (clones may be reused; create_file_with_contents refuses existing files)
  - name: "reset_run_dir"
    type: DeterministicStepComponent
    tool_name: "run_command"
    inputs:
      - from: "rm -rf .riskgate/run && mkdir -p .riskgate/run && printf ready"
        as: "command"
        literal: true
    toolset:
      - "run_command"
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  # 2. LLM semantic review -> writes .riskgate/run/verdict.json, final answer = markdown report
  - name: "semantic_review"
    type: AgentComponent
    prompt_id: "riskgate_semantic_review"
    inputs:
      - from: "context:project_id"
        as: "project_id"
      - from: "context:inputs.agent_platform_resource_context.merge_request_id"
        as: "mr_iid"
      - from: "context:inputs.agent_platform_resource_context.merge_request_web_url"
        as: "mr_url"
      - from: "context:inputs.agent_platform_resource_context.merge_request_diff_sha"
        as: "diff_sha"
    toolset:
      - "build_review_merge_request_context"
      - "get_merge_request"
      - "read_file"
      - "create_file_with_contents"
    ui_log_events:
      - "on_agent_final_answer"
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  # 3. Deterministic scoring: hard signals + LLM verdict + policy -> exactly "low"|"medium"|"high"
  - name: "score_tier"
    type: DeterministicStepComponent
    tool_name: "run_command"
    inputs:
      - from: "python3 .riskgate/score.py --policy .riskgate/policy.yml --verdict .riskgate/run/verdict.json --out .riskgate/run/tier > .riskgate/run/score.log 2>&1 && printf '%s' \"$(cat .riskgate/run/tier)\" || printf error"
        as: "command"
        literal: true
    toolset:
      - "run_command"
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  # 4a. low  -> hands-off label (CI reacts to the label: auto-merge, staging, validate, promote)
  - name: "label_low"
    type: DeterministicStepComponent
    tool_name: "update_merge_request"
    inputs:
      - from: "context:inputs.agent_platform_resource_context.merge_request_web_url"
        as: "url"
      - from: "riskgate::low,autonomy::hands-off"
        as: "add_labels"
        literal: true
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  # 4b. medium -> supervised label (human approval before prod, enforced in CI/environments)
  - name: "label_medium"
    type: DeterministicStepComponent
    tool_name: "update_merge_request"
    inputs:
      - from: "context:inputs.agent_platform_resource_context.merge_request_web_url"
        as: "url"
      - from: "riskgate::medium,autonomy::supervised"
        as: "add_labels"
        literal: true
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  # 4c. high (or scorer error) -> human gate in the session UI
  - name: "approval_gate"
    type: HumanInputComponent
    sends_response_to: "semantic_review"        # already ran (rule 9)
    interaction_type: "approval"
    message_template: |
      RiskGate scored this merge request HIGH (or could not score it).
      Scorer output: {{ tier_raw }}
      Review summary:
      {{ review }}
      Approve = allow merge after normal review (assisted). Modify = send feedback and re-review. Reject = block.
    inputs:
      - from: "context:score_tier.tool_responses"
        as: "tier_raw"
      - from: "context:semantic_review.final_answer"
        as: "review"
    ui_log_events:
      - "on_user_input_prompt"
      - "on_user_response"

  - name: "label_high_approved"
    type: DeterministicStepComponent
    tool_name: "update_merge_request"
    inputs:
      - from: "context:inputs.agent_platform_resource_context.merge_request_web_url"
        as: "url"
      - from: "riskgate::high,autonomy::assisted"
        as: "add_labels"
        literal: true
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  - name: "label_blocked"
    type: DeterministicStepComponent
    tool_name: "update_merge_request"
    inputs:
      - from: "context:inputs.agent_platform_resource_context.merge_request_web_url"
        as: "url"
      - from: "riskgate::blocked"
        as: "add_labels"
        literal: true
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  # 5. Deterministic report note (body = the agent's markdown report)
  - name: "post_report"
    type: DeterministicStepComponent
    tool_name: "create_merge_request_note"
    inputs:
      - from: "context:inputs.agent_platform_resource_context.merge_request_web_url"
        as: "url"
      - from: "context:semantic_review.final_answer"
        as: "body"
    ui_log_events:
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

prompts:
  - prompt_id: "riskgate_semantic_review"
    name: "RiskGate semantic review"
    unit_primitives: []
    prompt_template:
      system: |
        You are the semantic half of RiskGate. You judge how risky a merge request is to ship.
        Steps:
        1. Call build_review_merge_request_context (project_id and merge_request_iid below, only_diffs true).
        2. Read .riskgate/policy.yml with read_file to learn the risk domains.
        3. Create the file .riskgate/run/verdict.json with create_file_with_contents. It must be valid JSON:
           {"merge_request_iid": <int>, "diff_sha": "<sha>", "domains": {"<domain>": true|false, ...},
            "semantic_risk": "low"|"medium"|"high", "reasons": ["..."]}
           If the conversation contains reviewer feedback, take it into account.
        Never compute deployment decisions; the scorer does that.
        When the file is written, your final answer is a short markdown report for the merge request
        (heading "RiskGate review", 3-6 bullets). No further steps are needed after that.
      user: |
        Project ID: {{project_id}}
        Merge request IID: {{mr_iid}}
        Merge request URL: {{mr_url}}
        Diff head SHA: {{diff_sha}}
      placeholder: history
    params:
      timeout: 300

routers:
  - from: "reset_run_dir"
    condition:
      input: "context:reset_run_dir.tool_responses"
      routes:
        "Exit code: 0\nready": "semantic_review"
        "default_route": "abort"
  - from: "semantic_review"
    to: "score_tier"
  - from: "score_tier"
    condition:
      input: "context:score_tier.tool_responses"
      routes:
        "Exit code: 0\nlow": "label_low"
        "Exit code: 0\nmedium": "label_medium"
        "Exit code: 0\nhigh": "approval_gate"
        "default_route": "approval_gate"       # fail safe: unknown/error -> human
  - from: "approval_gate"
    condition:
      input: "context:approval_gate.approval"
      routes:
        "approve": "label_high_approved"
        "modify": "reset_run_dir"              # loop: re-review with the feedback in semantic_review history
        "reject": "label_blocked"
        "default_route": "label_blocked"
  - from: "label_low"
    to: "post_report"
  - from: "label_medium"
    to: "post_report"
  - from: "label_high_approved"
    to: "post_report"
  - from: "label_blocked"
    to: "post_report"
  - from: "post_report"
    to: "end"

flow:
  entry_point: "reset_run_dir"
  inputs:
    - category: agent_platform_resource_context
      input_schema:
        merge_request_id:
          type: string
          description: IID of the merge request
        merge_request_web_url:
          type: string
          format: uri
          description: Web URL of the merge request
        merge_request_diff_sha:
          type: string
          description: Head diff SHA of the merge request
```

Design notes for Example B:
- **Routing is deterministic** (`printf` keys plus `default_route`); the LLM never sets the tier directly.
- **The design fails safe.** An unknown output or a scorer error goes to the human gate, and an unknown approval value goes to `blocked`.
- The `modify` loop goes back through `reset_run_dir`, so the agent can create `verdict.json` again. The human feedback is already in `conversation_history:semantic_review` because `sends_response_to: semantic_review`.
- The `command` form needs the executor's `shell_command` capability. GitLab's resolve_sast 1.0.3 uses that form in CI. If validation complains, switch to `program: "sh"` with `args: "-c '...'"`; note that `RunCommand` splits args with `shlex`, so quote carefully.
- **The labels are the contract with CI.** `.gitlab-ci.yml` rules read `riskgate::*` and `autonomy::*` labels to decide whether to auto-merge, deploy to staging or promote to prod. Merging and promoting are **not** flow tools (§6.3).

### Example C: OneOffComponent with `execution_result` routing and `abort`. Trigger: **Pipeline events → Failed**

```yaml
version: "v1"
environment: ambient
coding_environment: none

components:
  - name: "triage"
    type: AgentComponent
    prompt_id: "triage_prompt"
    inputs:
      - from: "context:project_id"
        as: "project_id"
      - from: "context:goal"                          # full pipeline webhook payload (JSON)
        as: "pipeline_event"
      - from: "context:inputs.pipeline.source_branch"
        as: "source_branch"
        optional: true                                # absent if started by a non-pipeline trigger
    toolset:
      - "get_pipeline_failing_jobs"
      - "get_job_logs"
    ui_log_events:
      - "on_agent_final_answer"
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

  - name: "file_issue"
    type: OneOffComponent
    prompt_id: "file_issue_prompt"
    inputs:
      - from: "context:project_id"
        as: "project_id"
      - from: "context:triage.final_answer"
        as: "diagnosis"
    toolset:
      - "create_issue"
    max_correction_attempts: 2
    ui_log_events:
      - "on_tool_call_input"
      - "on_tool_execution_success"
      - "on_tool_execution_failed"

prompts:
  - prompt_id: "triage_prompt"
    name: "Pipeline triage"
    unit_primitives: []
    prompt_template:
      system: |
        You diagnose failed CI pipelines. Use get_pipeline_failing_jobs (pass the pipeline web URL
        from the event as url) and get_job_logs for at most 3 jobs.
        When you know the root cause, your final answer is a markdown diagnosis with sections
        "Failing jobs", "Root cause", "Suggested fix". No further steps are needed after that.
      user: |
        Project ID: {{project_id}}
        {% if source_branch %}Branch: {{source_branch}}{% endif %}
        Pipeline event payload:
        {{pipeline_event}}
      placeholder: history
    params:
      timeout: 240
  - prompt_id: "file_issue_prompt"
    name: "File triage issue"
    unit_primitives: []
    prompt_template:
      system: |
        Call create_issue exactly once in project {{project_id}} with a short title starting with
        "[CI failure]" and the diagnosis as the description, labels "ci-failure,riskgate".
      user: |
        {{diagnosis}}
      placeholder: history
    params:
      timeout: 60

routers:
  - from: "triage"
    to: "file_issue"
  - from: "file_issue"
    condition:
      input: "context:file_issue.execution_result"
      routes:
        "success": "end"
        "failed": "abort"
        "default_route": "abort"

flow:
  entry_point: "triage"
  inputs:
    - category: pipeline
      input_schema:
        source_branch:
          type: string
          description: Pipeline source branch
        source:
          type: string
          description: Pipeline source (push, merge_request_event, ...)
```

---

## 9. Facts that matter for RiskGate (beyond the spec)

- **Trigger chaining:** a flow cannot trigger another flow, because triggers require a human action (S13). The ways around this are:
  - **The REST API** `POST /api/v4/ai/duo_workflows/workflows` with `project_id`, `ai_catalog_item_consumer_id`, `goal`, `additional_context` and `start_workflow: true` (S17). Find the consumer ID with GraphQL `aiCatalogConfiguredItems(projectId:)`. When the `enforce_composite_identity_for_api_started_workflows` flag is on, the flow needs a composite-identity service account. Whether a call made with `CI_JOB_TOKEN` from a pipeline is accepted is **UNVERIFIED**; a human PAT works.
  - **The `start_flow` tool** inside a flow (§6.2). **UNVERIFIED** for composite-identity tokens.
- **Source-only, flag-gated trigger types** (Rails `ee/app/models/ai/flow_trigger.rb`; **UNVERIFIED on GitLab.com**):
  - `commit_to_default_branch` (id 8)
  - `scheduled` (id 9). This is "autonomous": it uses a provisioned service account, the run has no human, and it is behind the `autonomous_service_account_execution` feature flag.
  - The MR action filter also allows `merged`.

  These could serve RiskGate's monitoring stage if they are enabled.
- **GitLab already ships a `risk_classification` flow** (S8, 2026-09) with tool `submit_merge_request_risk_classification`:
  - The tool POSTs to `/api/v4/ai/duo_workflows/tools/risk_classification/results` with true/false claims per risk domain, and **Rails computes the score**.
  - It reads `agent_platform_risk_classification_context.domains` and `agent_platform_resource_context.merge_request_diff_sha`.
  - This is a strong reference design for "hard signals + LLM semantic review" and could be cited in the demo. Whether a custom flow may call that endpoint is **UNVERIFIED**.
- **Runner setup:**
  - Flows run as CI jobs. You need runners, or GitLab-hosted runners turned on.
  - Configure the image, `setup_script`, cache, `network_policy` and `id_tokens` in `.gitlab/duo/agent-config.yml`. It is read **from the default branch only**.
  - Push rules must allow the service account. Its author is the service account and its committer is the triggering human (S14).
- **Visibility:** session logs show only the configured `ui_log_events`. Enable `on_agent_final_answer` and the tool events, which help the demo video, and be careful about secrets in final answers (S1 security note).

---

## 10. Pitfall checklist before saving
- [ ] `version: "v1"`, `environment: ambient`, and no `name`, `description`, `product_group` or `response_schemas`.
- [ ] Component names and `entry_point` match `^[a-zA-Z0-9_]+$`, are unique, and the entry point exists.
- [ ] Every inline prompt has `prompt_id`, `name`, `unit_primitives: []` and `prompt_template`, and no `model` or `stop`.
- [ ] Every `{{var}}` matches an input `as` (or the last subkey). There are no unused non-optional inputs. Literal braces use `{% raw %}`.
- [ ] `project_id` is passed to every agent that uses GitLab tools.
- [ ] Every tool name is spelled exactly as in §6.2, because misspellings are silently dropped. Example: `gitlab__user_search` has a double underscore.
- [ ] DeterministicStep aliases equal the tool's parameter names, and the required parameters are present.
- [ ] Each component has exactly one outgoing router, and each conditional router has a `"default_route"`. Route keys are quoted strings.
- [ ] HumanInput: `interaction_type` is set explicitly, both `ui_log_events` are listed, `sends_response_to` names a component that already ran, and the router handles approve, modify and reject.
- [ ] `flow.inputs` declares only fields that are always present; there is no `optional` or `version_constraint`.
- [ ] The YAML is at most 40 KiB.
- [ ] Agent prompts end with an explicit stopping instruction (S9 Rule 4).

## 11. UNVERIFIED items (test these early)
1. The exact `context:goal` for Merge request and Work item trigger events. Use the resource-context envelope instead.
2. Whether `agent_platform_resource_context` is populated for custom flows triggered by MR events. The Rails source says yes, because `resource` is passed through; this has not been tested.
3. Whether the CI executor for custom flows always exposes the `shell_command` capability (the `command` form of `run_command`), and whether the `"Exit code: N\n<stdout>"` envelope is byte-exact in custom flows. It is relied on by GitLab's resolve_sast 1.0.3.
4. MCP tools in ambient custom flows: how servers are configured and what the tool names are.
5. Whether GitLab.com resolves `model_tags` and registry `prompt_version` for custom flows.
6. Whether `GITLAB_TOKEN` (`ai_workflows` scope) can call the MR merge and approve endpoints, play manual jobs, create releases and toggle feature flags.
7. Whether `start_flow` and `submit_merge_request_risk_classification` succeed from a custom flow.
8. What happens to the CI job while a HumanInputComponent waits: does the job end and resume, or keep running? Also how long a session can wait. Sessions are deleted 30 days after the last activity (S10).
9. How Reject behaves in the UI ("stops immediately" in the docs) compared with the code, where the `reject` route is followed.
10. Whether `create_file_with_contents` creates missing parent directories. Example B avoids the question with `mkdir -p`.
