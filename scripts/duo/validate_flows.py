#!/usr/bin/env python3
"""Validate RiskGate's GitLab Duo flow and custom agent files.

Flows (``flows/*.yml``: a catalog-sync wrapper around ``definition``) are checked against GitLab's
vendored ``flow_v2.json`` schema, then linted for what the schema cannot see but Duo Workflow Service
rejects or silently mishandles at run time (docs/research/flow-registry-v1.md §1 and §10): router
coverage, Jinja variables versus inputs, tool names and DeterministicStep parameters, and human-input
gates. Agents (``agents/*.yml``) are checked against the catalog-sync agent fields and the tool allowlist.

Usage: python scripts/duo/validate_flows.py [FILE ...] [--schema tools/schemas/flow_v2.json]
The exit status is 1 when any file has a problem.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from jinja2 import Environment, TemplateSyntaxError, meta

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCHEMA = REPO_ROOT / "tools" / "schemas" / "flow_v2.json"
DEFAULT_GLOBS = ("flows/*.yml", "agents/*.yml")

MAX_FLOW_BYTES = 40 * 1024  # AI Catalog limit for flow YAML
MAX_AGENT_BYTES = 80 * 1024  # AI Catalog limit for a custom agent
MAX_TOOLS_PER_AGENT = 8

LLM_COMPONENTS = ("AgentComponent", "OneOffComponent")
TERMINALS = frozenset({"end", "abort"})
RUNTIME_VARIABLES = frozenset({"history", "current_date", "current_time", "current_timezone"})
DEFAULT_LLM_INPUTS = ("context:goal",)
INPUT_TARGETS = frozenset(
    {"context", "status", "conversation_history", "ui_chat_log", "agent_context_limits"}
)
DETERMINISTIC_TARGETS = frozenset({"context", "conversation_history"})
ROUTER_TARGETS = frozenset({"context", "status"})
GLOBAL_CONTEXT_KEYS = frozenset(
    {
        "goal",
        "project_id",
        "project_http_url_to_repo",
        "project_default_branch",
        "namespace",
        "current_date",
        "workflow_id",
        "session_url",
        "gitlab_instance_type",
        "gitlab_instance_url",
        "gitlab_instance_version",
        "inputs",
    }
)
HUMAN_INPUT_EVENTS = frozenset({"on_user_input_prompt", "on_user_response"})
APPROVAL_ROUTES = frozenset({"approve", "modify", "reject", "default_route"})

# Tool names from the Duo Workflow Service registry (docs/research/flow-registry-v1.md §6.2). A name that is
# not registered is dropped without an error, so a typo silently removes a tool from an agent.
LOCAL_TOOLS = frozenset(
    {
        "read_file",
        "read_files",
        "create_file_with_contents",
        "edit_file",
        "list_dir",
        "find_files",
        "grep",
        "mkdir",
        "extract_lines_from_text",
        "run_tests",
        "finalize_code_review_findings",
        "bl_collect_and_flatten",
        "bl_dedup_findings",
        "bl_discover_and_cluster",
        "bl_prioritize_and_cap",
        "bl_write_sast_report",
        "run_command",
        "run_git_command",
        "create_plan",
        "add_new_task",
        "remove_task",
        "update_task_description",
        "get_plan",
        "set_task_status",
        "todo_write",
        "clarification_question",
        "render_ui",
        "handover_tool",
        "request_user_clarification_tool",
        "notify_me_when",
        "web_search",
    }
)
GITLAB_TOOLS = frozenset(
    {
        # read-only
        "get_merge_request",
        "list_merge_request_diffs",
        "list_all_merge_request_notes",
        "list_mr_discussions",
        "build_review_merge_request_context",
        "get_issue",
        "list_issues",
        "list_issue_notes",
        "get_issue_note",
        "get_work_item",
        "list_work_items",
        "get_work_item_notes",
        "get_work_item_statuses",
        "get_epic",
        "list_epics",
        "list_epic_notes",
        "get_pipeline_failing_jobs",
        "get_downstream_pipelines",
        "get_failing_bridge_jobs",
        "get_job_logs",
        "get_project",
        "get_repository_file",
        "get_repository_files",
        "list_repository_tree",
        "get_commit",
        "list_commits",
        "get_commit_diff",
        "get_commit_comments",
        "gitlab_group_project_search",
        "gitlab_issue_search",
        "gitlab_merge_request_search",
        "gitlab_milestone_search",
        "gitlab__user_search",
        "gitlab_blob_search",
        "gitlab_commit_search",
        "gitlab_wiki_blob_search",
        "gitlab_note_search",
        "gitlab_documentation_search",
        "list_vulnerabilities",
        "get_vulnerability_details",
        "evaluate_vuln_fp_status",
        "resolve_vulnerability_target_branch",
        "get_security_finding_details",
        "list_security_findings",
        "ascp_list_scans",
        "ascp_list_components",
        "list_instance_audit_events",
        "list_group_audit_events",
        "list_project_audit_events",
        "get_current_user",
        "get_session_context",
        "get_wiki_page",
        "ci_linter",
        "fetch_glql_schema",
        "get_glql_schema",
        "run_glql_query",
        "gitlab_api_get",
        "gitlab_graphql",
        # write
        "create_issue",
        "update_issue",
        "create_issue_note",
        "create_work_item",
        "update_work_item",
        "create_work_item_note",
        "create_merge_request",
        "update_merge_request",
        "add_merge_request_reviewers",
        "post_suggested_reviewers",
        "create_merge_request_note",
        "create_merge_request_diff_note",
        "reply_to_discussion",
        "set_discussion_resolved",
        "submit_mr_review",
        "post_duo_code_review",
        "post_duo_code_review_findings",
        "create_branch",
        "create_commit",
        "create_epic",
        "update_epic",
        "dismiss_vulnerability",
        "confirm_vulnerability",
        "revert_to_detected_vulnerability",
        "update_vulnerability_severity",
        "create_vulnerability_issue",
        "link_vulnerability_to_issue",
        "link_vulnerability_to_merge_request",
        "post_sast_fp_analysis_to_gitlab",
        "post_secret_fp_analysis_to_gitlab",
        "ascp_create_scan",
        "ascp_create_component",
        "ascp_create_security_context",
        "submit_merge_request_risk_classification",
        "update_form_fields",
        "update_form_permissions",
        "set_form_permissions",
        "start_flow",
    }
)
TOOL_ALLOWLIST = LOCAL_TOOLS | GITLAB_TOOLS


@dataclass(frozen=True)
class ToolForm:
    """One accepted parameter set of a tool: ``required`` must all be given, nothing outside ``allowed``."""

    allowed: frozenset[str]
    required: frozenset[str]

    def accepts(self, given: set[str]) -> bool:
        return self.required <= given <= self.allowed

    def describe(self) -> str:
        optional = sorted(self.allowed - self.required)
        extra = f" (optional: {', '.join(optional)})" if optional else ""
        return ", ".join(sorted(self.required)) + extra


def _form(allowed: Iterable[str], required: Iterable[str]) -> ToolForm:
    return ToolForm(allowed=frozenset(allowed) | frozenset(required), required=frozenset(required))


_MR_UPDATE_FIELDS = (
    "title",
    "description",
    "labels",
    "add_labels",
    "remove_labels",
    "state_event",
    "target_branch",
    "reviewer_ids",
    "assignee_ids",
    "milestone_id",
    "squash",
    "discussion_locked",
    "allow_collaboration",
    "remove_source_branch",
)
# DeterministicStepComponent input aliases are tool parameters; DWS rejects unknown or missing ones.
DETERMINISTIC_FORMS: dict[str, tuple[ToolForm, ...]] = {
    "run_command": (_form({"timeout"}, {"command"}), _form({"args", "timeout"}, {"program"})),
    "create_file_with_contents": (_form((), {"file_path", "contents"}),),
    "update_merge_request": (
        _form(_MR_UPDATE_FIELDS, {"url"}),
        _form(_MR_UPDATE_FIELDS, {"project_id", "merge_request_iid"}),
    ),
    "create_merge_request_note": (
        _form({"internal"}, {"url", "body"}),
        _form({"internal"}, {"project_id", "merge_request_iid", "body"}),
    ),
    "create_issue_note": (
        _form({"internal"}, {"url", "body"}),
        _form({"internal"}, {"project_id", "issue_iid", "body"}),
    ),
    "get_merge_request": (_form((), {"url"}), _form((), {"project_id", "merge_request_iid"})),
    "get_issue": (_form((), {"url"}), _form((), {"project_id", "issue_iid"})),
}

FLOW_WRAPPER_KEYS = ({"name", "description", "definition"}, {"public"})
AGENT_KEYS = (
    {"name", "description", "system_prompt", "tools"},
    {"public", "user_prompt", "mcp_tools", "mcp_servers", "consumers", "delete"},
)

_JINJA = Environment(autoescape=False)  # noqa: S701 - parses prompt templates, never renders HTML
_DEFINITION_LINE = re.compile(r"^definition:[ \t]*(?:#.*)?$")


@dataclass(frozen=True)
class FileReport:
    problems: list[str]
    summary: str


# --------------------------------------------------------------------------- loading and export


def load_schema(path: Path = DEFAULT_SCHEMA) -> dict[str, Any]:
    schema = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.Draft7Validator.check_schema(schema)
    return schema


def export_definition(source_text: str) -> str:
    """The wrapper's ``definition`` as standalone YAML for the GitLab UI, keeping comments when possible."""
    doc = yaml.safe_load(source_text)
    if not isinstance(doc, dict) or not isinstance(doc.get("definition"), dict):
        raise ValueError("the file has no top-level `definition` mapping")
    block = _definition_block(source_text)
    if block is not None and yaml.safe_load(block) == doc["definition"]:
        return block
    return yaml.dump(
        doc["definition"], Dumper=_BlockDumper, sort_keys=False, allow_unicode=True, width=10_000
    )


def _definition_block(source_text: str) -> str | None:
    lines = source_text.splitlines()
    start = next((index for index, line in enumerate(lines) if _DEFINITION_LINE.match(line)), None)
    if start is None:
        return None
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line and not line[0].isspace() and not line.startswith("#"):
            break
        body.append(line)
    while body and (not body[-1].strip() or body[-1].startswith("#")):
        body.pop()
    text = textwrap.dedent("\n".join(body)).strip("\n")
    return text + "\n" if text else None


class _BlockDumper(yaml.SafeDumper):
    """Writes prompts as literal blocks and other multi-line strings (route keys) as one-line escapes."""


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if value.endswith("\n") else '"' if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_BlockDumper.add_representer(str, _represent_str)


# --------------------------------------------------------------------------- files


def check_file(path: Path, schema: Mapping[str, Any]) -> FileReport:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return FileReport([f"cannot read the file: {exc}"], "")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return FileReport([f"invalid YAML: {exc}"], "")
    if isinstance(doc, dict) and "definition" in doc:
        return check_flow_document(doc, text, schema)
    if isinstance(doc, dict) and "system_prompt" in doc:
        size = len(text.encode("utf-8"))
        return FileReport(check_agent_document(doc, size), f"agent, {_kib(size)} of {_kib(MAX_AGENT_BYTES)}")
    return FileReport(["neither a flow (no `definition`) nor an agent (no `system_prompt`)"], "")


def check_flow_document(doc: Mapping[str, Any], source_text: str, schema: Mapping[str, Any]) -> FileReport:
    problems = _check_keys(doc, *FLOW_WRAPPER_KEYS, where="wrapper")
    problems += _check_text(doc, "name", 3, 255) + _check_text(doc, "description", 1, 1024)
    if "public" in doc and not isinstance(doc["public"], bool):
        problems.append("public must be true or false")
    definition = doc.get("definition")
    if not isinstance(definition, dict):
        return FileReport([*problems, "definition must be a mapping"], "")
    exported = export_definition(source_text)
    size = len(exported.encode("utf-8"))
    if size > MAX_FLOW_BYTES:
        problems.append(f"the definition is {size} bytes; GitLab accepts at most {MAX_FLOW_BYTES}")
    schema_errors = schema_problems(definition, exported, schema)
    problems += schema_errors
    if not schema_errors:  # the lint rules assume the structure the schema guarantees
        problems += check_definition(definition)
    return FileReport(problems, f"definition {_kib(size)} of {_kib(MAX_FLOW_BYTES)}")


def schema_problems(
    definition: Mapping[str, Any], yaml_definition: str, schema: Mapping[str, Any]
) -> list[str]:
    """Validate like GitLab Rails, which adds ``yaml_definition`` (the YAML source) before validating."""
    instance = {**definition, "yaml_definition": yaml_definition}
    errors = sorted(
        jsonschema.Draft7Validator(schema).iter_errors(instance),
        key=lambda error: [str(p) for p in error.path],
    )
    return [
        f"schema: {'/'.join(str(part) for part in error.path) or '(root)'}: {error.message}"
        for error in errors
    ]


def check_agent_document(doc: Mapping[str, Any], size: int) -> list[str]:
    problems = _check_keys(doc, *AGENT_KEYS, where="agent")
    problems += _check_text(doc, "name", 3, 255) + _check_text(doc, "description", 1, 1024)
    problems += _check_text(doc, "system_prompt", 1, MAX_AGENT_BYTES)
    if "public" in doc and not isinstance(doc["public"], bool):
        problems.append("public must be true or false")
    tools = doc.get("tools")
    if not isinstance(tools, list) or not tools or not all(isinstance(tool, str) for tool in tools):
        problems.append("tools must be a non-empty list of tool names")
    else:
        problems += [f"unknown tool {tool!r}" for tool in tools if tool not in TOOL_ALLOWLIST]
        problems += [f"tool {tool!r} is listed twice" for tool, count in Counter(tools).items() if count > 1]
    if size > MAX_AGENT_BYTES:
        problems.append(f"the agent file is {size} bytes; GitLab accepts at most {MAX_AGENT_BYTES}")
    return problems


def _check_keys(doc: Mapping[str, Any], required: set[str], optional: set[str], *, where: str) -> list[str]:
    problems = [f"{where}: missing key {key!r}" for key in sorted(required - doc.keys())]
    unknown = sorted(str(key) for key in doc.keys() - required - optional)
    problems += [f"{where}: unknown key {key!r}" for key in unknown]
    return problems


def _check_text(doc: Mapping[str, Any], key: str, minimum: int, maximum: int) -> list[str]:
    value = doc.get(key)
    if key not in doc:
        return []
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        return [f"{key} must be a string of {minimum} to {maximum} characters"]
    return []


# --------------------------------------------------------------------------- definition lint


def check_definition(definition: Mapping[str, Any]) -> list[str]:
    """Lint a schema-valid flow definition for the rules Duo Workflow Service enforces or needs."""
    components_list = definition["components"]
    components = {component["name"]: component for component in components_list}
    routers = definition.get("routers", [])
    problems = [
        f"component name {name!r} is used {count} times"
        for name, count in Counter(component["name"] for component in components_list).items()
        if count > 1
    ]
    problems += _check_routers(definition["flow"].get("entry_point"), routers, components)
    problems += _check_prompts(definition.get("prompts", []), components)
    problems += _check_tools(components)
    problems += _check_deterministic_steps(components)
    problems += _check_human_inputs(routers, components)
    problems += _check_input_sources(components)
    return problems


def input_alias(item: str | Mapping[str, Any]) -> str:
    """The template variable an input provides: ``as``, else the last path segment, else the target."""
    if isinstance(item, Mapping):
        if item.get("as"):
            return str(item["as"])
        source = str(item["from"])
    else:
        source = item
    target, _, path = source.partition(":")
    return path.rsplit(".", 1)[-1] if path else target


def _component_inputs(component: Mapping[str, Any]) -> list[Any]:
    default = DEFAULT_LLM_INPUTS if component["type"] in LLM_COMPONENTS else ()
    return list(component.get("inputs", default))


def _edges(routers: Iterable[Mapping[str, Any]]) -> dict[str, set[str]]:
    edges: dict[str, set[str]] = {}
    for router in routers:
        targets = [router["to"]] if "to" in router else list(router["condition"]["routes"].values())
        edges.setdefault(router["from"], set()).update(targets)
    return edges


def _reachable(edges: Mapping[str, set[str]], start: str) -> set[str]:
    seen = {start}
    pending = [start]
    while pending:
        for target in edges.get(pending.pop(), ()):
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


def _check_routers(
    entry: Any, routers: Sequence[Mapping[str, Any]], components: Mapping[str, Any]
) -> list[str]:
    problems = []
    if entry not in components:
        problems.append(f"flow.entry_point {entry!r} is not a component")
    for router in routers:
        source = router["from"]
        where = f"router from {source!r}"
        if source not in components:
            problems.append(f"{where}: there is no such component")
        targets = [router["to"]] if "to" in router else list(router["condition"]["routes"].values())
        problems += [
            f"{where}: unknown target {target!r}"
            for target in targets
            if target not in components and target not in TERMINALS
        ]
        if "condition" in router:
            problems += _check_condition(where, router["condition"], components)
    outgoing = Counter(router["from"] for router in routers)
    problems += [
        f"component {name!r} has {outgoing[name]} outgoing routers; it needs exactly one"
        for name in components
        if outgoing[name] != 1
    ]
    if entry in components:
        reachable = _reachable(_edges(routers), entry)
        problems += [
            f"component {name!r} is unreachable from the entry point"
            for name in components
            if name not in reachable
        ]
    return problems


def _check_condition(where: str, condition: Mapping[str, Any], components: Mapping[str, Any]) -> list[str]:
    problems = []
    routes = condition["routes"]
    if "default_route" not in routes:
        problems.append(
            f"{where}: a conditional router needs a 'default_route' (a missing match raises KeyError)"
        )
    target, _, path = condition["input"].partition(":")
    if target not in ROUTER_TARGETS:
        problems.append(
            f"{where}: the router input must read context:... or status, got {condition['input']!r}"
        )
    name, _, output = path.partition(".")
    if output == "tool_responses" and components.get(name, {}).get("tool_name") == "run_command":
        bad = [key for key in routes if key != "default_route" and not key.startswith("Exit code: ")]
        if bad:
            problems.append(
                f"{where}: run_command responses look like 'Exit code: <N>\\n<stdout>'; these keys never match: {bad}"
            )
    return problems


def _check_prompts(prompts: Sequence[Mapping[str, Any]], components: Mapping[str, Any]) -> list[str]:
    problems = [
        f"prompt id {prompt_id!r} is defined {count} times"
        for prompt_id, count in Counter(prompt["prompt_id"] for prompt in prompts).items()
        if count > 1
    ]
    by_id = {prompt["prompt_id"]: prompt for prompt in prompts}
    used: set[str] = set()
    for name, component in components.items():
        if component["type"] not in LLM_COMPONENTS or component.get("prompt_version"):
            continue
        prompt_id = component["prompt_id"]
        prompt = by_id.get(prompt_id)
        if prompt is None:
            problems.append(f"component {name!r}: prompt {prompt_id!r} is not defined in prompts")
            continue
        used.add(prompt_id)
        template = prompt["prompt_template"]
        variables: set[str] = set()
        for part in ("system", "user"):
            found, errors = _template_variables(template.get(part, ""))
            variables |= found
            problems += [f"prompt {prompt_id!r} {part}: {error}" for error in errors]
        where = f"component {name!r} (prompt {prompt_id!r})"
        problems += _check_variable_coverage(where, _component_inputs(component), variables)
        if component["type"] == "AgentComponent" and "final answer" not in template.get("system", "").lower():
            problems.append(
                f"prompt {prompt_id!r}: state the stopping condition ('... your final answer is ...')"
            )
    problems += [
        f"prompt {prompt_id!r} is not used by any component" for prompt_id in sorted(by_id.keys() - used)
    ]
    return problems


def _template_variables(text: str) -> tuple[set[str], list[str]]:
    try:
        parsed = _JINJA.parse(text)
    except TemplateSyntaxError as exc:
        return set(), [f"Jinja syntax error on line {exc.lineno}: {exc.message}"]
    return set(meta.find_undeclared_variables(parsed)), []


def _check_variable_coverage(where: str, inputs: Iterable[Any], variables: set[str]) -> list[str]:
    optional_by_alias: dict[str, bool] = {}
    for item in inputs:
        optional_by_alias[input_alias(item)] = isinstance(item, Mapping) and bool(item.get("optional"))
    missing = sorted(variables - optional_by_alias.keys() - RUNTIME_VARIABLES)
    unused = sorted(
        alias for alias, optional in optional_by_alias.items() if not optional and alias not in variables
    )
    problems = [
        f"{where}: template variable {variable!r} comes from no input (literal braces need raw blocks)"
        for variable in missing
    ]
    problems += [f"{where}: input {alias!r} is never used in the template" for alias in unused]
    return problems


def _tool_name(item: str | Mapping[str, Any]) -> str:
    return item if isinstance(item, str) else next(iter(item))


def _check_tools(components: Mapping[str, Any]) -> list[str]:
    problems = []
    for name, component in components.items():
        tools = [_tool_name(item) for item in component.get("toolset", [])]
        problems += [
            f"component {name!r}: unknown tool {tool!r} (GitLab drops unknown tools without an error)"
            for tool in tools
            if tool not in TOOL_ALLOWLIST
        ]
        problems += [
            f"component {name!r}: tool {tool!r} is listed twice"
            for tool, n in Counter(tools).items()
            if n > 1
        ]
        if component["type"] in LLM_COMPONENTS:
            if len(tools) > MAX_TOOLS_PER_AGENT:
                problems.append(
                    f"component {name!r} has {len(tools)} tools; keep agents at {MAX_TOOLS_PER_AGENT} or fewer"
                )
            aliases = {input_alias(item) for item in _component_inputs(component)}
            if any(tool in GITLAB_TOOLS for tool in tools) and "project_id" not in aliases:
                problems.append(f"component {name!r} uses GitLab tools but has no input aliased 'project_id'")
        elif component["type"] == "DeterministicStepComponent":
            tool = component["tool_name"]
            if tool not in TOOL_ALLOWLIST:
                problems.append(f"component {name!r}: unknown tool_name {tool!r}")
            if tools and tool not in tools:
                problems.append(f"component {name!r}: toolset must contain tool_name {tool!r}")
    return problems


def _check_deterministic_steps(components: Mapping[str, Any]) -> list[str]:
    problems = []
    for name, component in components.items():
        if component["type"] != "DeterministicStepComponent":
            continue
        tool = component["tool_name"]
        forms = DETERMINISTIC_FORMS.get(tool)
        given = {input_alias(item) for item in component.get("inputs", [])}
        if forms is not None and not any(form.accepts(given) for form in forms):
            expected = " | ".join(form.describe() for form in forms)
            problems.append(f"component {name!r}: {tool} parameters {sorted(given)} do not match {expected}")
    return problems


def _check_human_inputs(routers: Sequence[Mapping[str, Any]], components: Mapping[str, Any]) -> list[str]:
    problems = []
    edges = _edges(routers)
    router_by_source = {router["from"]: router for router in routers}
    for name, component in components.items():
        if component["type"] != "HumanInputComponent":
            continue
        missing_events = sorted(HUMAN_INPUT_EVENTS - set(component.get("ui_log_events", [])))
        if missing_events:
            problems.append(f"human input {name!r}: ui_log_events must include {missing_events}")
        if "interaction_type" not in component:
            problems.append(f"human input {name!r}: set interaction_type explicitly")
        target = component["sends_response_to"]
        if components.get(target, {}).get("type") not in LLM_COMPONENTS:
            problems.append(f"human input {name!r}: sends_response_to {target!r} is not an agent component")
        elif target == name or name not in _reachable(edges, target):
            problems.append(
                f"human input {name!r}: sends_response_to {target!r} must run before this component"
            )
        variables, errors = _template_variables(component["message_template"])
        problems += [f"human input {name!r} message_template: {error}" for error in errors]
        problems += _check_variable_coverage(f"human input {name!r}", component.get("inputs", []), variables)
        problems += _check_gate_router(
            name, component.get("interaction_type", "approval"), router_by_source.get(name)
        )
    return problems


def _check_gate_router(name: str, interaction: str, router: Mapping[str, Any] | None) -> list[str]:
    if router is None:
        return []
    condition = router.get("condition")
    if interaction != "approval":
        return [f"input gate {name!r} has no .approval output; use a plain `to:` router"] if condition else []
    if condition is None or condition["input"] != f"context:{name}.approval":
        return [f"approval gate {name!r} needs a conditional router on context:{name}.approval"]
    missing = sorted(APPROVAL_ROUTES - condition["routes"].keys())
    return [f"approval gate {name!r} router must handle {missing}"] if missing else []


def _check_input_sources(components: Mapping[str, Any]) -> list[str]:
    problems = []
    for name, component in components.items():
        targets = (
            DETERMINISTIC_TARGETS if component["type"] == "DeterministicStepComponent" else INPUT_TARGETS
        )
        for item in _component_inputs(component):
            if isinstance(item, Mapping) and item.get("literal"):
                continue
            source = item if isinstance(item, str) else str(item["from"])
            target, separator, path = source.partition(":")
            if not separator or target not in targets:
                problems.append(
                    f"component {name!r}: input {source!r} must read {sorted(targets)} or be literal"
                )
                continue
            head = path.split(".", 1)[0]
            if target == "context" and head and head not in components and head not in GLOBAL_CONTEXT_KEYS:
                problems.append(f"component {name!r}: input {source!r} names no component or context key")
    return problems


# --------------------------------------------------------------------------- command line


def _kib(size: int) -> str:
    return f"{size / 1024:.1f} KiB"


def _display(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate RiskGate Duo flow and agent definitions.")
    parser.add_argument("files", nargs="*", type=Path, help=f"default: {' '.join(DEFAULT_GLOBS)}")
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA, help="flow_v2.json JSON schema")
    args = parser.parse_args(argv)
    files = args.files or sorted(path for pattern in DEFAULT_GLOBS for path in REPO_ROOT.glob(pattern))
    if not files:
        print("no flow or agent files found", file=sys.stderr)
        return 1
    schema = load_schema(args.schema)
    failed = 0
    for path in files:
        report = check_file(path, schema)
        name = _display(path)
        if report.problems:
            failed += 1
            print("\n".join(f"{name}: {problem}" for problem in report.problems))
        else:
            print(f"ok {name} ({report.summary})")
    print(f"{len(files) - failed} of {len(files)} files valid")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
