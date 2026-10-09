"""``riskgate-flow``: the deterministic steps of RiskGate's GitLab Duo flows.

Each command runs in a flow ``run_command`` step and writes exactly one route token to stdout with no
trailing newline, so a router can match ``"Exit code: 0\\n<token>"``. Details go to
``.riskgate/run/log.txt`` and stderr. The exit code is always 0: an unexpected failure prints
``error`` and the router's ``default_route`` takes over.

Agents and these commands exchange data through JSON files in ``.riskgate/run/`` (SPEC 6.4);
``state.json`` holds the commands' own counters and the issue/MR being worked on.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from riskgate.areas import normalize_path
from riskgate.config import ConfigError, load_config
from riskgate.policy import AUTONOMY_ORDER, BLOCKED, Policy, PolicyError, load_policy, matches_any
from riskgate.report import NEXT_STEPS, REPORT_MARKER, parse_report_note
from riskgate.scoring import Decision
from riskgate.semantic import render_semantic_note, validate_verdict

# Named explicitly: under ``python -m riskgate.flowctl`` (how the flows call it) __name__ is "__main__".
log = logging.getLogger("riskgate.flowctl")

RUN_DIR = Path(".riskgate/run")
POLICY_PATH = ".riskgate/policy.yml"
CONFIG_PATH = ".riskgate/config.yml"

GOAL_FILE = "goal.txt"
RESOURCE_FILES = ("resource_url.txt", "work_item_url.txt")
STATE_FILE = "state.json"
PLAN_FILE = "plan.json"
MR_FILE = "mr.json"
SEMANTIC_FILE = "semantic.json"
INCIDENT_FILE = "incident.json"
REMEDIATION_FILE = "remediation.json"
LOG_FILE = "log.txt"

HANDOFF_MARKER = "<!-- riskgate:handoff v1 -->"
INCIDENT_MARKER = "<!-- riskgate:incident v1 -->"
INCIDENT_SUMMARY_MARKER = "<!-- riskgate:incident-summary v1 -->"

TRACKING_LABEL = "riskgate"
INCIDENT_LABEL = "riskgate-incident"
REVERT_LABEL = "riskgate-revert"
SCOPED_LABELS = tuple(f"riskgate::{level}" for level in (*AUTONOMY_ORDER, BLOCKED))
GUARDED_RULES = ("self-modification", "infrastructure")
PLAN_RISKS = ("low", "medium", "high")
DEFAULT_ENVIRONMENT = "production"
HEALTH_WINDOW_MINUTES = 10
POLL_SECONDS = 10.0
ERROR = "error"

# Every token a command can print (besides ``error``). The flow routers are tested against this table.
TOKENS: dict[str, tuple[str, ...]] = {
    "init": ("go", "skip"),
    "plan-gate": ("proceed", "approve"),
    "find-mr": ("found", "missing"),
    "post-semantic": ("posted", "skipped"),
    "wait-pipeline": ("passed", "failed", "running", "none", "canceled", "timeout"),
    "fix-attempt": ("retry", "exhausted"),
    "handoff": (*AUTONOMY_ORDER, "unknown"),
    "escalate": ("done",),
    "incident-init": ("ok", "no_context"),
    "remediation-route": ("revert", "none"),
    "revert": ("opened", "failed"),
    "incident-close": ("done",),
}

# GitLab pipeline status -> wait-pipeline token. Anything else (created, pending, running, ...) is "running".
# "manual" means every automatic job passed and the pipeline waits for a human action.
PIPELINE_TOKENS = {
    "success": "passed",
    "manual": "passed",
    "failed": "failed",
    "canceled": "canceled",
    "canceling": "canceled",
    "skipped": "canceled",
}
TERMINAL_WAIT_TOKENS = frozenset({"passed", "failed", "canceled"})

REJECTED_TEXT = (
    "A human rejected the implementation plan in the GitLab Duo session, so RiskGate stopped before "
    "writing any code. Update the issue and mention the flow again to retry."
)
GENERIC_BLOCKER = "The delivery flow could not finish on its own."


class FlowError(RuntimeError):
    """The flow cannot continue from the current run state."""


class RunFileError(ValueError):
    """A run-directory file exists but does not hold the expected JSON."""


class GitLabAPI(Protocol):
    """The part of ``riskgate.gitlab.GitLabClient`` (SPEC 5) that the flow steps use."""

    def get_issue(self, project: str, iid: int) -> dict: ...
    def list_issue_notes(self, project: str, iid: int) -> list[dict]: ...
    def create_issue_note(self, project: str, iid: int, body: str) -> dict: ...
    def upsert_issue_note(self, project: str, iid: int, marker: str, body: str) -> dict: ...
    def get_mr(self, project: str, iid: int) -> dict: ...
    def list_mrs(self, project: str, **params: Any) -> list[dict]: ...
    def get_mr_changes(self, project: str, iid: int) -> list[dict]: ...
    def list_mr_notes(self, project: str, iid: int, sort: str = "desc") -> list[dict]: ...
    def create_mr_note(self, project: str, iid: int, body: str) -> dict: ...
    def update_mr_labels(
        self, project: str, iid: int, add: Iterable[str] = (), remove: Iterable[str] = ()
    ) -> dict: ...
    def list_mr_pipelines(self, project: str, iid: int) -> list[dict]: ...
    def get_file(self, project: str, path: str, ref: str) -> str | None: ...
    def get_commit(self, project: str, sha: str) -> dict: ...
    def create_branch(self, project: str, branch: str, ref: str) -> dict: ...
    def create_commit(
        self, project: str, branch: str, message: str, actions: list[dict], start_branch: str | None = None
    ) -> dict: ...
    def create_mr(
        self,
        project: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        labels: Iterable[str] = (),
    ) -> dict: ...


# (url, bearer token or None, tool name, arguments) -> tool result; see riskgate.ops.mcp_client.call_tool.
McpCaller = Callable[[str, str | None, str, dict[str, Any]], Any]
Handler = Callable[["FlowContext", argparse.Namespace], str]


def flow_client() -> GitLabAPI:
    """The flow job's client: ``GITLAB_TOKEN`` as a bearer token against ``GITLAB_BASE_URL``."""
    # Imported here so the commands that need no API (plan-gate, fix-attempt, ...) never load it.
    from riskgate.gitlab import GitLabClient

    return GitLabClient.from_flow_env()


# --------------------------------------------------------------------------- run directory and context


@dataclass(frozen=True)
class RunDir:
    path: Path

    def file(self, name: str) -> Path:
        return self.path / name

    def read_text(self, name: str) -> str | None:
        file = self.file(name)
        return file.read_text(encoding="utf-8-sig") if file.is_file() else None

    def read_json(self, name: str) -> Any:
        """The parsed file, or None if it does not exist. A Markdown code fence around the JSON is tolerated."""
        text = self.read_text(name)
        if text is None:
            return None
        try:
            return json.loads(_strip_code_fence(text))
        except json.JSONDecodeError as exc:
            raise RunFileError(f"{name} is not valid JSON ({exc})") from exc

    def write_json(self, name: str, data: Any) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        self.file(name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def archive(self, name: str, archived_name: str) -> None:
        """Rename ``name`` so an agent re-entered by a loop can create it again."""
        file = self.file(name)
        if file.is_file():
            file.replace(self.file(archived_name))

    def state(self) -> dict[str, Any]:
        state = self.read_json(STATE_FILE)
        if state is None:
            return {}
        if not isinstance(state, dict):
            raise RunFileError(f"{STATE_FILE} must hold a JSON object")
        return state

    def save_state(self, state: Mapping[str, Any]) -> None:
        self.write_json(STATE_FILE, dict(state))


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    body = stripped.split("\n", 1)[1] if "\n" in stripped else ""
    body = body.rstrip()
    return body[:-3] if body.endswith("```") else body


@dataclass
class FlowContext:
    run: RunDir
    client_factory: Callable[[], GitLabAPI] = flow_client
    mcp_call: McpCaller | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    _client: GitLabAPI | None = field(default=None, init=False, repr=False)
    _policy: Policy | None = field(default=None, init=False, repr=False)

    @property
    def project(self) -> str:
        project = os.environ.get("CI_PROJECT_ID") or os.environ.get("DUO_WORKFLOW_PROJECT_ID")
        if not project:
            raise FlowError("neither CI_PROJECT_ID nor DUO_WORKFLOW_PROJECT_ID is set")
        return project

    @property
    def default_branch(self) -> str:
        return os.environ.get("CI_DEFAULT_BRANCH") or "main"

    @property
    def client(self) -> GitLabAPI:
        if self._client is None:
            self._client = self.client_factory()
        return self._client

    def policy(self) -> Policy:
        if self._policy is None:
            self._policy = load_policy(POLICY_PATH)
        return self._policy

    def timestamp(self, moment: float | None = None) -> str:
        return datetime.fromtimestamp(self.clock() if moment is None else moment, UTC).isoformat(
            timespec="seconds"
        )


# --------------------------------------------------------------------------- goal parsing

_DIGITS = re.compile(r"\d+")
_CONTEXT = re.compile(r"Context:\s*\{\s*([A-Za-z_ ]+?)\s+IID:\s*(\d+)\s*\}", re.IGNORECASE)
_ISSUE_URL = re.compile(r"/-/(?:issues|work_items)/(\d+)(?!\d)")
_ISSUE_KINDS = frozenset({"issue", "workitem"})
_MR_REF = re.compile(r"(?<![\w!])!(\d+)(?!\d)")
# "revision: x", "Revision = `x`" and Markdown "**Revision:** `x`".
_REVISION = re.compile(r"\brevision\b[*_\s]*[:=][*_\s]*`?([A-Za-z0-9][A-Za-z0-9._-]*)`?", re.IGNORECASE)
_CLOSING_REF = re.compile(r"\b(?:closes|fixes|resolves)\s+#(\d+)(?!\d)", re.IGNORECASE)


def parse_issue_iid(goal: str) -> int | None:
    """The issue IID a flow goal refers to, or None.

    Accepted, in this order: a bare number; a mention's ``Context: {Issue IID: N}``; JSON with
    ``issue_iid``, ``iid`` or a webhook-style ``object_attributes.iid``; an issue or work item URL.
    A mention on another kind of resource (``Context: {MergeRequest IID: N}``) gives None.
    """
    text = goal.strip()
    if _DIGITS.fullmatch(text):
        return _positive_int(text)
    context = _CONTEXT.search(text)
    if context:
        kind = re.sub(r"[\s_]", "", context.group(1)).lower()
        return _positive_int(context.group(2)) if kind in _ISSUE_KINDS else None
    data = _json_object(text)
    if data is not None:
        iid = _iid_from_json(data)
        if iid is not None:
            return iid
    return parse_issue_url(text)


def parse_issue_url(text: str) -> int | None:
    """The IID in the first ``/-/issues/N`` or ``/-/work_items/N`` URL of ``text``."""
    match = _ISSUE_URL.search(text)
    return _positive_int(match.group(1)) if match else None


def is_mention(goal: str) -> bool:
    """Mention goals look like ``Input: <comment>\\nContext: {Issue IID: N}``."""
    return "Input:" in goal


def _json_object(text: str) -> dict[str, Any] | None:
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _iid_from_json(data: Mapping[str, Any]) -> int | None:
    for key in ("issue_iid", "iid"):
        iid = _positive_int(data.get(key))
        if iid is not None:
            return iid
    attributes = data.get("object_attributes")
    if data.get("object_kind") in ("issue", "work_item") and isinstance(attributes, dict):
        return _positive_int(attributes.get("iid"))
    return None


# --------------------------------------------------------------------------- delivery flow


def cmd_init(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Find the issue; ``go`` if it carries the ``riskgate`` label or the flow was mentioned on it."""
    goal = ctx.run.read_text(GOAL_FILE) or ""
    iid = parse_issue_iid(goal) or _iid_from_resource_files(ctx.run)
    if iid is None:
        log.info("no issue IID in the goal or the resource context; nothing to do")
        return "skip"
    issue = ctx.client.get_issue(ctx.project, iid)
    labels = _label_names(issue)
    ctx.run.save_state(
        {
            "issue_iid": iid,
            "issue_title": issue.get("title"),
            "issue_url": issue.get("web_url"),
            "fix_attempts": 0,
            "wait_started_at": None,
            "mr_iid": None,
        }
    )
    if INCIDENT_LABEL in labels or issue.get("issue_type") == "incident":
        log.info("#%s is an incident; the incident flow handles it", iid)
        return "skip"
    if TRACKING_LABEL in labels or is_mention(goal):
        return "go"
    log.info("#%s has no %r label and the flow was not mentioned on it", iid, TRACKING_LABEL)
    return "skip"


def _iid_from_resource_files(run: RunDir) -> int | None:
    for name in RESOURCE_FILES:
        iid = parse_issue_url(run.read_text(name) or "")
        if iid is not None:
            return iid
    return None


def validate_plan(obj: Any) -> dict[str, Any]:
    """Check ``plan.json`` (SPEC 6.4) and return it normalized; raises ValueError with the reason."""
    if obj is None:
        raise ValueError("the planner wrote no plan.json")
    if not isinstance(obj, dict):
        raise ValueError("plan.json must hold a JSON object")
    issue_iid = _positive_int(obj.get("issue_iid"))
    if issue_iid is None:
        raise ValueError("plan.json needs a positive integer issue_iid")
    summary = obj.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("plan.json needs a non-empty summary")
    risk = obj.get("risk")
    if risk not in PLAN_RISKS:
        raise ValueError(f"plan.json risk must be one of {', '.join(PLAN_RISKS)}, got {risk!r}")
    plan = {"issue_iid": issue_iid, "summary": summary.strip(), "risk": risk}
    for key in ("files", "tests", "acceptance"):
        items = obj.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, str) and item.strip() for item in items):
            raise ValueError(f"plan.json {key} must be a list of non-empty strings")
        plan[key] = [item.strip() for item in items]
    if not plan["files"]:
        raise ValueError("plan.json lists no files")
    return plan


def cmd_plan_gate(ctx: FlowContext, args: argparse.Namespace) -> str:
    """``approve`` (human plan approval) for a missing or invalid plan, a risky plan or guarded paths."""
    state = ctx.run.state()
    reasons = _plan_approval_reasons(ctx, state)
    if not reasons:
        return "proceed"
    log.info("the plan needs human approval: %s", "; ".join(reasons))
    state["plan_approval_reasons"] = reasons
    ctx.run.save_state(state)
    issue_iid = _positive_int(state.get("issue_iid"))
    if issue_iid is not None:
        _best_effort(
            "post the plan-approval note",
            ctx.client.create_issue_note,
            ctx.project,
            issue_iid,
            _plan_approval_note(reasons),
        )
    return "approve"


def _plan_approval_reasons(ctx: FlowContext, state: Mapping[str, Any]) -> list[str]:
    try:
        plan = validate_plan(ctx.run.read_json(PLAN_FILE))
    except ValueError as exc:
        return [f"the plan is unusable: {exc}"]
    reasons = []
    expected = _positive_int(state.get("issue_iid"))
    if expected is not None and plan["issue_iid"] != expected:
        reasons.append(f"the plan is for #{plan['issue_iid']}, not #{expected}")
    try:
        policy = ctx.policy()
    except PolicyError as exc:
        return [*reasons, f"the policy cannot be loaded: {exc}"]
    if plan["risk"] in policy.flow.plan_approval_on_risk:
        reasons.append(f"the planner rated the risk {plan['risk']}")
    globs = policy.rule_globs(*GUARDED_RULES)
    guarded = [path for path in plan["files"] if matches_any(normalize_path(path), globs)]
    if guarded:
        reasons.append("the plan changes guarded paths: " + ", ".join(guarded))
    return reasons


def _plan_approval_note(reasons: Iterable[str]) -> str:
    lines = [
        "### RiskGate plan needs approval",
        "",
        "A human must approve this plan before any code is written:",
    ]
    lines += [f"- {reason}" for reason in reasons]
    lines += [
        "",
        "Approve, modify or reject it in the GitLab Duo session (**AI > Sessions**; a To-Do item links to it).",
    ]
    return "\n".join(lines)


def cmd_find_mr(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Locate the MR the developer opened: ``mr.json``, else by branch name, else by issue reference."""
    state = ctx.run.state()
    issue_iid = _require_int(state, "issue_iid")
    mr = _mr_from_run_file(ctx) or _search_open_mr(ctx, issue_iid)
    if mr is None:
        state["blocker"] = "The developer agent did not open a merge request for this issue."
        ctx.run.save_state(state)
        return "missing"
    state.update(mr_iid=mr["iid"], source_branch=mr.get("source_branch"), mr_url=mr.get("web_url"))
    ctx.run.save_state(state)
    log.info("working on !%s (%s)", mr["iid"], mr.get("source_branch"))
    return "found"


def _mr_from_run_file(ctx: FlowContext) -> dict | None:
    try:
        data = ctx.run.read_json(MR_FILE)
    except RunFileError as exc:
        log.warning("%s; searching for the merge request instead", exc)
        return None
    iid = _positive_int(data.get("mr_iid")) if isinstance(data, dict) else None
    if iid is None:
        if data is not None:
            log.warning("%s has no usable mr_iid; searching for the merge request instead", MR_FILE)
        return None
    mr = _best_effort(f"fetch !{iid} from {MR_FILE}", ctx.client.get_mr, ctx.project, iid)
    if mr is None or mr.get("state") != "opened":
        log.warning("!%s from %s is not an open merge request; searching instead", iid, MR_FILE)
        return None
    return mr


def _search_open_mr(ctx: FlowContext, issue_iid: int) -> dict | None:
    prefix = f"riskgate/{issue_iid}-"
    opened = ctx.client.list_mrs(ctx.project, state="opened")
    by_branch = [mr for mr in opened if str(mr.get("source_branch") or "").startswith(prefix)]
    if by_branch:
        return _newest(by_branch)
    reference = re.compile(rf"#{issue_iid}(?!\d)")
    labelled = ctx.client.list_mrs(ctx.project, state="opened", labels=TRACKING_LABEL)
    linked = [
        mr
        for mr in labelled
        if TRACKING_LABEL in _label_names(mr) and reference.search(mr.get("description") or "")
    ]
    return _newest(linked) if linked else None


def cmd_post_semantic(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Post the reviewer's verdict as the MR's semantic note, bound to the MR head commit."""
    state = ctx.run.state()
    mr_iid = _require_int(state, "mr_iid")
    review_round = (_positive_int(state.get("semantic_rounds")) or 0) + 1
    state["semantic_rounds"] = review_round
    try:
        return _post_semantic(ctx, state, mr_iid)
    finally:
        ctx.run.archive(SEMANTIC_FILE, f"semantic-{review_round}.json")
        ctx.run.save_state(state)


def _post_semantic(ctx: FlowContext, state: dict[str, Any], mr_iid: int) -> str:
    try:
        data = ctx.run.read_json(SEMANTIC_FILE)
        if data is None:
            raise ValueError(f"the reviewer wrote no {SEMANTIC_FILE}")
        verdict = validate_verdict(data)
    except ValueError as exc:
        log.warning("semantic review unavailable: %s", exc)
        ctx.client.create_mr_note(ctx.project, mr_iid, _semantic_unavailable_note(str(exc)))
        state["semantic_score"] = None
        return "skipped"
    mr = ctx.client.get_mr(ctx.project, mr_iid)
    verdict.sha = mr.get("sha") or None
    verdict.mr_iid = mr_iid
    ctx.client.create_mr_note(ctx.project, mr_iid, render_semantic_note(verdict))
    state["semantic_score"] = verdict.score
    return "posted"


def _semantic_unavailable_note(reason: str) -> str:
    return (
        "### RiskGate semantic review unavailable\n\n"
        f"The semantic reviewer did not produce a usable verdict ({_one_line(reason)}). "
        "The risk gate counts the semantic input as missing (0.5) and lists it under missing inputs.\n"
    )


def cmd_wait_pipeline(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Poll the MR head pipeline for up to ``--max-seconds``; ``timeout`` after the policy's total budget."""
    budget_minutes = ctx.policy().flow.max_pipeline_wait_minutes
    state = ctx.run.state()
    mr_iid = _require_int(state, "mr_iid")
    started = _wait_started(ctx, state)
    stop_at = ctx.clock() + max(args.max_seconds, 0.0)
    while True:
        route, pipeline = _head_pipeline(ctx, mr_iid)
        if pipeline is not None:
            state.update(
                pipeline_id=pipeline.get("id"),
                pipeline_url=pipeline.get("web_url"),
                pipeline_status=pipeline.get("status"),
            )
        if route in TERMINAL_WAIT_TOKENS:
            if route == "canceled":
                state["blocker"] = f"The merge request pipeline ended as {state.get('pipeline_status')}."
            break
        if ctx.clock() - started > budget_minutes * 60:
            state["blocker"] = f"The merge request pipeline did not finish within {budget_minutes} minutes."
            route = "timeout"
            break
        if ctx.clock() + POLL_SECONDS > stop_at:
            break
        ctx.sleep(POLL_SECONDS)
    ctx.run.save_state(state)
    return route


def _wait_started(ctx: FlowContext, state: dict[str, Any]) -> float:
    started = _parse_timestamp(state.get("wait_started_at"))
    if started is None:
        started = ctx.clock()
        state["wait_started_at"] = ctx.timestamp(started)
        ctx.run.save_state(state)
    return started


def _parse_timestamp(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def _head_pipeline(ctx: FlowContext, mr_iid: int) -> tuple[str, dict | None]:
    sha = ctx.client.get_mr(ctx.project, mr_iid).get("sha")
    pipelines = [
        pipeline
        for pipeline in ctx.client.list_mr_pipelines(ctx.project, mr_iid)
        if sha and pipeline.get("sha") == sha
    ]
    if not pipelines:
        return "none", None
    pipeline = max(pipelines, key=lambda item: _positive_int(item.get("id")) or 0)
    return PIPELINE_TOKENS.get(str(pipeline.get("status")), "running"), pipeline


def cmd_fix_attempt(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Spend one automatic fix attempt, or report the budget as exhausted."""
    limit = ctx.policy().flow.max_fix_attempts
    state = ctx.run.state()
    attempts = _non_negative_int(state.get("fix_attempts"))
    if attempts >= limit:
        state["blocker"] = (
            f"The merge request pipeline still fails after {attempts} automatic fix attempts (limit {limit})."
        )
        ctx.run.save_state(state)
        return "exhausted"
    state["fix_attempts"] = attempts + 1
    state["wait_started_at"] = None  # the new commit gets a fresh pipeline wait budget
    ctx.run.save_state(state)
    return "retry"


def cmd_handoff(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Tell the issue what the gate decided and what happens next; print the autonomy level."""
    state = ctx.run.state()
    issue_iid = _require_int(state, "issue_iid")
    mr_iid = _require_int(state, "mr_iid")
    mr = ctx.client.get_mr(ctx.project, mr_iid)
    decision = _report_decision(ctx, mr_iid)
    level = _decision_label(mr) or (decision.autonomy if decision is not None else None)
    body = _handoff_note(mr, level, decision, state)
    ctx.client.upsert_issue_note(ctx.project, issue_iid, HANDOFF_MARKER, body)
    state["autonomy"] = level
    ctx.run.save_state(state)
    return level if level in AUTONOMY_ORDER else "unknown"


def _decision_label(mr: Mapping[str, Any]) -> str | None:
    labels = _label_names(mr)
    for level in (BLOCKED, *reversed(AUTONOMY_ORDER)):
        if f"riskgate::{level}" in labels:
            return level
    return None


def _report_decision(ctx: FlowContext, mr_iid: int) -> Decision | None:
    notes = _best_effort(f"list the notes of !{mr_iid}", ctx.client.list_mr_notes, ctx.project, mr_iid) or []
    for note in notes:
        body = note.get("body") or ""
        if body.startswith(REPORT_MARKER):
            return parse_report_note(body)
    return None


def _handoff_note(
    mr: Mapping[str, Any], level: str | None, decision: Decision | None, state: Mapping[str, Any]
) -> str:
    ref = _mr_ref(mr)
    lines = [HANDOFF_MARKER]
    if level in NEXT_STEPS:
        score = f" (score {decision.score:.3f})" if decision is not None else ""
        lines += [
            f"### RiskGate handoff · {ref} → **{level.upper()}**",
            "",
            f"The merge request pipeline passed and the risk gate decided **{level}**{score}.",
            "",
            f"**What happens next:** {NEXT_STEPS[level]}",
        ]
        if decision is not None:
            lines.append(f"**Rollout plan:** {_rollout_text(decision.rollout)}")
    else:
        lines += [
            f"### RiskGate handoff · {ref}",
            "",
            "The merge request pipeline passed, but the risk gate has not published a decision "
            f"(no `riskgate::` label or report note). A human should review {ref}.",
        ]
    lines += ["", f"- Merge request: {ref}"]
    if state.get("pipeline_id"):
        pipeline = _link(f"#{state['pipeline_id']}", state.get("pipeline_url"))
        lines.append(f"- Pipeline: {pipeline}")
    lines.append(f"- Automatic fix attempts: {_non_negative_int(state.get('fix_attempts'))}")
    return "\n".join(lines) + "\n"


def _rollout_text(rollout: Mapping[str, Any]) -> str:
    return (
        f"canary {rollout.get('canary_percent', 'n/a')}% · bake {rollout.get('bake_minutes', 'n/a')} min · "
        f"max error ratio {rollout.get('max_error_ratio', 'n/a')} · promotion {rollout.get('promotion', 'n/a')}"
    )


def cmd_escalate(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Explain on the issue (and MR) why a human is needed, and pin the MR to assisted (blocked if rejected)."""
    state = _state_or_empty(ctx.run)
    rejected = args.reason == "rejected"
    explanation = REJECTED_TEXT if rejected else str(state.get("blocker") or GENERIC_BLOCKER)
    issue_iid = _positive_int(state.get("issue_iid"))
    mr_iid = _positive_int(state.get("mr_iid"))
    label = f"riskgate::{BLOCKED if rejected else 'assisted'}"
    body = _escalation_note(ctx.run, explanation, state, label if mr_iid else None)
    if issue_iid is not None:
        _best_effort(
            "post the escalation note on the issue",
            ctx.client.create_issue_note,
            ctx.project,
            issue_iid,
            body,
        )
    if mr_iid is not None:
        _best_effort(
            "post the escalation note on the MR", ctx.client.create_mr_note, ctx.project, mr_iid, body
        )
        _best_effort(
            f"label !{mr_iid} {label}",
            ctx.client.update_mr_labels,
            ctx.project,
            mr_iid,
            add=[label],
            remove=[other for other in SCOPED_LABELS if other != label],
        )
    if issue_iid is None and mr_iid is None:
        log.warning("no issue or merge request is known; the escalation is only logged: %s", explanation)
    state["escalated"] = args.reason
    ctx.run.save_state(state)
    return "done"


def _escalation_note(run: RunDir, explanation: str, state: Mapping[str, Any], label: str | None) -> str:
    lines = ["### RiskGate needs a human", "", explanation, ""]
    if state.get("issue_iid"):
        lines.append(f"- Issue: #{state['issue_iid']}")
    if label:
        mr = _link(f"!{state['mr_iid']}", state.get("mr_url"))
        lines.append(f"- Merge request: {mr}, labelled `{label}`: nothing merges or deploys without a human.")
    if state.get("pipeline_id"):
        pipeline = _link(f"#{state['pipeline_id']}", state.get("pipeline_url"))
        lines.append(f"- Last pipeline: {pipeline} ({state.get('pipeline_status') or 'unknown'})")
    attempts = _non_negative_int(state.get("fix_attempts"))
    if attempts:
        lines.append(f"- Automatic fix attempts: {attempts}")
        lines += [f"  {n}. {summary}" for n, summary in _fix_summaries(run, attempts)]
    return "\n".join(lines) + "\n"


def _fix_summaries(run: RunDir, attempts: int) -> list[tuple[int, str]]:
    summaries = []
    for attempt in range(1, attempts + 1):
        try:
            data = run.read_json(f"fix-{attempt}.json")
        except RunFileError:
            data = None
        summary = data.get("summary") if isinstance(data, dict) else None
        summaries.append((attempt, _one_line(summary) if isinstance(summary, str) else "no summary recorded"))
    return summaries


# --------------------------------------------------------------------------- incident flow


def cmd_incident_init(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Build ``incident.json`` from the goal and the incident issue, plus a best-effort ops snapshot."""
    goal = ctx.run.read_text(GOAL_FILE) or ""
    incident = _incident_from_goal(goal)
    if incident is None:
        incident_iid = parse_issue_iid(goal)
        if incident_iid is None:
            log.info("the goal names no incident")
            return "no_context"
        incident = _blank_incident(incident_iid)
    if incident["incident_iid"] is not None and (incident["mr_iid"] is None or incident["revision"] is None):
        _enrich_from_issue(ctx, incident)
    if incident["incident_iid"] is None and incident["mr_iid"] is None:
        log.info("neither the incident issue nor the offending merge request is known")
        return "no_context"
    incident["health"], incident["revisions"] = _ops_snapshot(
        ctx, incident["environment"], incident["revision"]
    )
    ctx.run.write_json(INCIDENT_FILE, incident)
    ctx.run.save_state({"incident_iid": incident["incident_iid"], "mr_iid": incident["mr_iid"]})
    return "ok"


def _blank_incident(incident_iid: int | None) -> dict[str, Any]:
    return {
        "incident_iid": incident_iid,
        "mr_iid": None,
        "revision": None,
        "environment": DEFAULT_ENVIRONMENT,
        "reason": "",
        "health": None,
        "revisions": None,
    }


def _incident_from_goal(goal: str) -> dict[str, Any] | None:
    """The JSON goal CI sends through the Flows API (``riskgate incident --start-flow``)."""
    data = _json_object(goal.strip())
    if data is None or data.get("kind") != "riskgate-incident":
        return None
    incident = _blank_incident(_positive_int(data.get("incident_iid")))
    incident["mr_iid"] = _positive_int(data.get("mr_iid"))
    revision = data.get("revision")
    incident["revision"] = revision.strip() if isinstance(revision, str) and revision.strip() else None
    environment = data.get("environment")
    if isinstance(environment, str) and environment.strip():
        incident["environment"] = environment.strip()
    reason = data.get("reason")
    incident["reason"] = reason.strip() if isinstance(reason, str) else ""
    return incident


def _enrich_from_issue(ctx: FlowContext, incident: dict[str, Any]) -> None:
    """Fill the MR, revision and reason from the incident issue and its CI evidence note."""
    iid = incident["incident_iid"]
    issue = _best_effort(f"fetch incident #{iid}", ctx.client.get_issue, ctx.project, iid)
    if issue is None:
        return
    texts = [issue.get("description") or ""]
    notes = _best_effort(f"list the notes of #{iid}", ctx.client.list_issue_notes, ctx.project, iid) or []
    texts += [
        note.get("body") or "" for note in notes if (note.get("body") or "").startswith(INCIDENT_MARKER)
    ]
    text = "\n".join(texts)
    if incident["mr_iid"] is None and (match := _MR_REF.search(text)):
        incident["mr_iid"] = _positive_int(match.group(1))
    if incident["revision"] is None and (match := _REVISION.search(text)):
        incident["revision"] = match.group(1)
    if not incident["reason"]:
        incident["reason"] = str(issue.get("title") or "")


def _ops_snapshot(ctx: FlowContext, environment: str, revision: str | None) -> tuple[Any, list | None]:
    """Service health and revisions from the riskgate-ops MCP server, authenticated with the job's ID token."""
    endpoint = _ops_endpoint()
    caller = _mcp_caller(ctx) if endpoint else None
    if endpoint is None or caller is None:
        return None, None
    token = os.environ.get("RISKGATE_ID_TOKEN") or None
    health_args: dict[str, Any] = {"environment": environment, "minutes": HEALTH_WINDOW_MINUTES}
    if revision:
        health_args["revision"] = revision
    health = _best_effort(
        "query get_service_health", caller, endpoint, token, "get_service_health", health_args
    )
    revisions = _best_effort(
        "query list_revisions", caller, endpoint, token, "list_revisions", {"environment": environment}
    )
    return health, _as_list(revisions)


def _ops_endpoint() -> str | None:
    try:
        base = load_config(CONFIG_PATH).urls.ops.strip().rstrip("/")
    except ConfigError as exc:
        log.warning("cannot read %s: %s", CONFIG_PATH, exc)
        return None
    if not base:
        log.info("no ops MCP URL (RISKGATE_OPS_URL or urls.ops in %s); no health snapshot", CONFIG_PATH)
        return None
    return base if base.endswith("/mcp") else f"{base}/mcp"


def _mcp_caller(ctx: FlowContext) -> McpCaller | None:
    if ctx.mcp_call is not None:
        return ctx.mcp_call
    try:
        from riskgate.ops.mcp_client import call_tool
    except ImportError as exc:
        log.warning("the MCP client is unavailable (%s); no health snapshot", exc)
        return None
    return call_tool


def _as_list(value: Any) -> list | None:
    if value is None or isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("revisions", "result"):
            if isinstance(value.get(key), list):
                return value[key]
    return [value]


def cmd_remediation_route(ctx: FlowContext, args: argparse.Namespace) -> str:
    """``revert`` only when the investigator asked for it in ``remediation.json``."""
    try:
        remediation = ctx.run.read_json(REMEDIATION_FILE)
    except RunFileError as exc:
        log.warning("%s; no remediation", exc)
        return "none"
    action = remediation.get("action") if isinstance(remediation, dict) else None
    log.info("investigator remediation: %s", action)
    return "revert" if action == "revert" else "none"


def restore_action(path: str, before: str | None, current: str | None) -> dict[str, str] | None:
    """The ``create_commit`` action that puts ``path`` back to ``before`` (None means absent)."""
    if before is None:
        return None if current is None else {"action": "delete", "file_path": path}
    if current is None:
        return {"action": "create", "file_path": path, "content": before}
    if current == before:
        return None
    return {"action": "update", "file_path": path, "content": before}


def cmd_revert(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Open a deterministic revert MR through the API: every file !N touched goes back to its pre-merge content."""
    incident = _json_or_empty(ctx.run, INCIDENT_FILE)
    state = _state_or_empty(ctx.run)
    mr_iid = _positive_int(incident.get("mr_iid"))
    if mr_iid is None:
        return _revert_failed(ctx, state, "the incident does not name the merge request to revert")
    mr = ctx.client.get_mr(ctx.project, mr_iid)
    if mr.get("state") != "merged":
        return _revert_failed(ctx, state, f"!{mr_iid} is not merged (state {mr.get('state')})")
    merge_sha = mr.get("merge_commit_sha") or mr.get("squash_commit_sha")
    if not merge_sha:
        return _revert_failed(ctx, state, f"!{mr_iid} has no merge or squash commit")
    branch = f"riskgate/revert-{mr_iid}"
    existing = _open_mr_from_branch(ctx, branch)
    if existing is not None:
        log.info("revert MR !%s already exists", existing.get("iid"))
        return _revert_opened(ctx, state, existing)
    parent = _first_parent(ctx, merge_sha)
    actions = _revert_actions(ctx, parent, ctx.client.get_mr_changes(ctx.project, mr_iid))
    if not actions:
        return _revert_failed(
            ctx, state, f"{ctx.default_branch} already matches the content before !{mr_iid}"
        )
    incident_iid = _positive_int(incident.get("incident_iid"))
    title = f'Revert "{mr.get("title") or f"!{mr_iid}"}"'
    ctx.client.create_branch(ctx.project, branch, ctx.default_branch)
    ctx.client.create_commit(
        ctx.project, branch, _revert_commit_message(title, mr_iid, merge_sha, incident_iid), actions
    )
    revert_mr = ctx.client.create_mr(
        ctx.project,
        branch,
        ctx.default_branch,
        title,
        _revert_description(mr_iid, incident_iid, parent, actions),
        labels=(TRACKING_LABEL, REVERT_LABEL),
    )
    return _revert_opened(ctx, state, revert_mr)


def _open_mr_from_branch(ctx: FlowContext, branch: str) -> dict | None:
    mrs = ctx.client.list_mrs(ctx.project, state="opened", source_branch=branch)
    matching = [mr for mr in mrs if mr.get("source_branch") == branch]
    return _newest(matching) if matching else None


def _first_parent(ctx: FlowContext, sha: str) -> str:
    parents = ctx.client.get_commit(ctx.project, sha).get("parent_ids") or []
    if not parents:
        raise FlowError(f"commit {sha} has no parent")
    return str(parents[0])


def _revert_actions(
    ctx: FlowContext, parent: str, changes: Iterable[Mapping[str, Any]]
) -> list[dict[str, str]]:
    paths = sorted(
        {path for change in changes for path in (change.get("old_path"), change.get("new_path")) if path}
    )
    actions = []
    for path in paths:
        before = ctx.client.get_file(ctx.project, path, parent)
        current = ctx.client.get_file(ctx.project, path, ctx.default_branch)
        action = restore_action(path, before, current)
        if action is not None:
            actions.append(action)
    return actions


def _revert_commit_message(title: str, mr_iid: int, merge_sha: str, incident_iid: int | None) -> str:
    incident = f" (incident #{incident_iid})" if incident_iid else ""
    return (
        f"{title}\n\nThis reverts merge request !{mr_iid} (merge commit {merge_sha}), "
        f"whose production canary failed{incident}.\n\nRiskGate-Revert-Of: !{mr_iid}\n"
    )


def _revert_description(mr_iid: int, incident_iid: int | None, parent: str, actions: list[dict]) -> str:
    lines = [f"RiskGate-Revert-Of: !{mr_iid}", ""]
    if incident_iid:
        lines += [f"Relates to #{incident_iid}", ""]
    lines += [
        f"Automatic revert opened by the RiskGate incident flow. Every file that !{mr_iid} touched is "
        f"restored to its content at `{parent}`, the parent of its merge commit. The risk gate fast-tracks "
        "this merge request only after verifying that it is an exact revert.",
        "",
    ]
    lines += [f"- `{action['file_path']}` ({action['action']})" for action in actions]
    return "\n".join(lines) + "\n"


def _revert_opened(ctx: FlowContext, state: dict[str, Any], mr: Mapping[str, Any]) -> str:
    state.update(revert_mr_iid=mr.get("iid"), revert_mr_url=mr.get("web_url"))
    ctx.run.save_state(state)
    return "opened"


def _revert_failed(ctx: FlowContext, state: dict[str, Any], reason: str) -> str:
    log.warning("no revert merge request: %s", reason)
    state["revert_error"] = reason
    ctx.run.save_state(state)
    return "failed"


def cmd_incident_close(ctx: FlowContext, args: argparse.Namespace) -> str:
    """Summarize the investigation and remediation on the incident issue and the original issue."""
    incident = _json_or_empty(ctx.run, INCIDENT_FILE)
    remediation = _json_or_empty(ctx.run, REMEDIATION_FILE)
    state = _state_or_empty(ctx.run)
    incident_iid = _positive_int(incident.get("incident_iid"))
    mr_iid = _positive_int(incident.get("mr_iid"))
    if incident_iid is not None:
        _best_effort(
            "post the incident summary",
            ctx.client.upsert_issue_note,
            ctx.project,
            incident_iid,
            INCIDENT_SUMMARY_MARKER,
            _incident_summary(incident, remediation, state),
        )
    original = _original_issue(ctx, mr_iid) if mr_iid is not None else None
    if original is not None and original != incident_iid:
        _best_effort(
            "note the rollback on the original issue",
            ctx.client.create_issue_note,
            ctx.project,
            original,
            _original_issue_note(mr_iid, incident_iid, state),
        )
    return "done"


def _original_issue(ctx: FlowContext, mr_iid: int) -> int | None:
    mr = _best_effort(f"fetch !{mr_iid}", ctx.client.get_mr, ctx.project, mr_iid)
    match = _CLOSING_REF.search((mr or {}).get("description") or "")
    return _positive_int(match.group(1)) if match else None


def _incident_summary(
    incident: Mapping[str, Any], remediation: Mapping[str, Any], state: Mapping[str, Any]
) -> str:
    mr_iid = incident.get("mr_iid")
    action = remediation.get("action") if remediation.get("action") in ("revert", "none") else "none"
    reason = _one_line(str(remediation.get("reason") or "no reason recorded"))
    lines = [
        INCIDENT_SUMMARY_MARKER,
        "### RiskGate incident close-out",
        "",
        f"**Remediation:** {action}: {reason}",
    ]
    if action == "revert":
        if state.get("revert_mr_iid"):
            revert = _link(f"!{state['revert_mr_iid']}", state.get("revert_mr_url"))
            lines.append(
                f"**Revert merge request:** {revert} (`RiskGate-Revert-Of: !{mr_iid}`). The risk gate "
                "fast-tracks it only after verifying that it is an exact revert."
            )
        else:
            problem = state.get("revert_error") or state.get("blocker") or "unknown error"
            lines.append(f"**Revert failed:** {_one_line(str(problem))}. A human must revert !{mr_iid}.")
    details = [
        f"merge request !{mr_iid}" if mr_iid else None,
        f"revision `{incident['revision']}`" if incident.get("revision") else None,
        f"environment {incident.get('environment') or DEFAULT_ENVIRONMENT}",
    ]
    lines.append("**Offending change:** " + " · ".join(item for item in details if item))
    lines.append(f"**Health at investigation:** {_health_text(incident.get('health'))}")
    return "\n".join(lines) + "\n"


def _health_text(health: Any) -> str:
    if not isinstance(health, dict) or not health:
        return "not available (the riskgate-ops MCP server was not reachable)"
    items = [f"{key} {value}" for key, value in health.items() if isinstance(value, str | int | float | bool)]
    return _one_line(", ".join(items)) or "reported without scalar metrics"


def _original_issue_note(mr_iid: int | None, incident_iid: int | None, state: Mapping[str, Any]) -> str:
    incident = f" Incident: #{incident_iid}." if incident_iid else ""
    if state.get("revert_mr_iid"):
        revert_mr = _link(f"!{state['revert_mr_iid']}", state.get("revert_mr_url"))
        revert = f"Revert: {revert_mr}."
    else:
        revert = f"No revert merge request was opened; a human must decide how to restore !{mr_iid}."
    return (
        "### RiskGate: this change was rolled back in production\n\n"
        f"!{mr_iid} failed its production canary and traffic went back to the stable revision.{incident} {revert}\n"
    )


# --------------------------------------------------------------------------- helpers


def _best_effort(what: str, call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a non-essential API call; log its failure and return None so the step still prints its token."""
    try:
        return call(*args, **kwargs)
    except Exception as exc:  # any client or network error: the route token matters more than this call
        log.warning("could not %s: %s", what, exc)
        return None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number > 0 else None
    return None


def _non_negative_int(value: Any) -> int:
    return _positive_int(value) or 0


def _require_int(state: Mapping[str, Any], key: str) -> int:
    value = _positive_int(state.get(key))
    if value is None:
        raise FlowError(f"{STATE_FILE} has no {key}; an earlier step did not finish")
    return value


def _state_or_empty(run: RunDir) -> dict[str, Any]:
    try:
        return run.state()
    except RunFileError as exc:
        log.warning("%s; starting from an empty state", exc)
        return {}


def _json_or_empty(run: RunDir, name: str) -> dict[str, Any]:
    try:
        data = run.read_json(name)
    except RunFileError as exc:
        log.warning("%s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _label_names(resource: Mapping[str, Any]) -> set[str]:
    names = set()
    for label in resource.get("labels") or ():
        name = label.get("name") if isinstance(label, dict) else label
        if isinstance(name, str):
            names.add(name)
    return names


def _newest(items: Iterable[dict]) -> dict:
    return max(items, key=lambda item: _positive_int(item.get("iid")) or 0)


def _mr_ref(mr: Mapping[str, Any]) -> str:
    return _link(f"!{mr.get('iid')}", mr.get("web_url"))


def _link(text: str, url: Any) -> str:
    return f"[{text}]({url})" if isinstance(url, str) and url else text


def _one_line(text: str, limit: int = 300) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 3] + "..."


def _record_blocker(run: RunDir, message: str) -> None:
    try:
        state = run.state()
        state["blocker"] = _one_line(message)
        run.save_state(state)
    except (OSError, RunFileError) as exc:
        log.warning("could not record the failure in %s: %s", STATE_FILE, exc)


# --------------------------------------------------------------------------- command line

COMMANDS: dict[str, tuple[Handler, str]] = {
    "init": (cmd_init, "find the issue; go if it is labelled riskgate or the flow was mentioned"),
    "plan-gate": (cmd_plan_gate, "decide whether the plan needs a human approval"),
    "find-mr": (cmd_find_mr, "locate the merge request the developer opened"),
    "post-semantic": (cmd_post_semantic, "post semantic.json as the MR's semantic review note"),
    "wait-pipeline": (cmd_wait_pipeline, "poll the MR head pipeline"),
    "fix-attempt": (cmd_fix_attempt, "spend one automatic fix attempt"),
    "handoff": (cmd_handoff, "post the gate decision and next steps on the issue"),
    "escalate": (cmd_escalate, "ask a human to take over"),
    "incident-init": (cmd_incident_init, "build incident.json from the goal, the issue and riskgate-ops"),
    "remediation-route": (cmd_remediation_route, "route on remediation.json"),
    "revert": (cmd_revert, "open the deterministic revert merge request"),
    "incident-close": (cmd_incident_close, "post the incident close-out notes"),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="riskgate-flow",
        description="Deterministic steps of the RiskGate Duo flows. Prints one route token, exits 0.",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name, (handler, help_text) in COMMANDS.items():
        command = commands.add_parser(name, help=help_text, description=help_text)
        command.set_defaults(handler=handler)
        if name == "wait-pipeline":
            command.add_argument(
                "--max-seconds", type=float, default=100.0, help="poll for at most this long"
            )
        elif name == "escalate":
            command.add_argument("--reason", choices=("auto", "rejected"), default="auto")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[], GitLabAPI] = flow_client,
    mcp_call: McpCaller | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> int:
    """Run one command, print its route token without a newline, and return 0."""
    run = RunDir(RUN_DIR)
    with _command_logging(run):
        context = FlowContext(
            run=run, client_factory=client_factory, mcp_call=mcp_call, sleep=sleep, clock=clock
        )
        token = _dispatch(context, argv)
    sys.stdout.write(token)
    sys.stdout.flush()
    return 0


def _dispatch(context: FlowContext, argv: Sequence[str] | None) -> str:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code in (0, None):  # --help was printed
            return ""
        log.error("invalid arguments: %s", " ".join(argv if argv is not None else sys.argv[1:]))
        return ERROR
    try:
        token = args.handler(context, args)
    except Exception as exc:  # the contract: print "error" and let the router's default_route handle it
        log.exception("riskgate-flow %s failed", args.command)
        _record_blocker(context.run, f"Step {args.command} failed unexpectedly: {type(exc).__name__}: {exc}")
        return ERROR
    log.info("riskgate-flow %s -> %s", args.command, token)
    return token


@contextmanager
def _command_logging(run: RunDir) -> Iterator[None]:
    """Send this package's logs to stderr and append them to the run directory's log file."""
    logger = logging.getLogger("riskgate")
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        run.path.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(run.file(LOG_FILE), encoding="utf-8"))
    except OSError as exc:
        sys.stderr.write(f"riskgate-flow: cannot write {run.file(LOG_FILE)}: {exc}\n")
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    previous_level = logger.level
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield
    finally:
        for handler in handlers:
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(previous_level)


if __name__ == "__main__":
    raise SystemExit(main())
