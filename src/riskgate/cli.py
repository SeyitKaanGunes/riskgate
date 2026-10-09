"""The ``riskgate`` command line: features, scoring, the MR gate, rollout planning, releases and reporting.

Logs go to stderr; machine output goes to files, or to stdout where a command says so. Remote steps in
the CI commands are best-effort: a GitLab or Ledger failure is logged as a warning and the command
carries on, so the gate's computation never depends on the network.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import quote

from riskgate.calibrate import dump_policy, propose, update_policy_text
from riskgate.config import DEFAULT_CONFIG_PATH, Config, ConfigError, load_config
from riskgate.diffutil import DiffError, git_diff, parse_unified_diff
from riskgate.features import (
    FeatureInputs,
    Features,
    apply_area_trust,
    area_trust_from_api,
    compute_features,
    coverage_from_cobertura,
    from_json,
    load_security_reports,
    to_json,
)
from riskgate.gitlab import (
    GitLabClient,
    GitLabError,
    Project,
    dry_run_from_env,
    env_flag,
    first_note_with_marker,
    note_has_marker,
)
from riskgate.ledger.models import OUTCOMES as LEDGER_OUTCOMES
from riskgate.ledger_client import LedgerClient
from riskgate.policy import AUTONOMY_ORDER, BLOCKED, DEFAULT_POLICY_PATH, Policy, PolicyError, load_policy
from riskgate.report import (
    OUTCOMES,
    REPORT_MARKER,
    SUMMARY_MARKER,
    parse_report_note,
    summary_markdown,
    to_dotenv,
    to_markdown,
)
from riskgate.rollout import rollout_for
from riskgate.scoring import Decision, decide
from riskgate.semantic import (
    SEMANTIC_MARKER,
    SemanticVerdict,
    fenced_json,
    parse_semantic_note,
    validate_verdict,
)
from riskgate.supplychain import Component, load_sbom

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

DECISION_LABEL_PREFIX = "riskgate::"
DECISION_LEVELS = (*AUTONOMY_ORDER, BLOCKED)
TRACKING_LABEL = "riskgate"
INCIDENT_LABEL = "riskgate-incident"
REVIEW_MARKER = "<!-- riskgate:review v1 -->"
INCIDENT_MARKER = "<!-- riskgate:incident v1 -->"
FIX_ATTEMPT_TRAILER = "RiskGate-Fix-Attempt:"
POLICY_REPO_PATH = ".riskgate/policy.yml"
TRUSTED_AUTHORS_ENV = "RISKGATE_TRUSTED_AUTHORS"
DEVELOPER_ACCESS_LEVEL = 30
SEMANTIC_POLL_SECONDS = 15.0
NEUTRAL_SCORE = 0.5
BASELINE_COVERAGE_JOB = "test"
BASELINE_COVERAGE_FILE = "coverage.xml"
BASELINE_SBOM_JOB = "sbom:image"
BASELINE_SBOM_FILE = "gl-sbom-image.cdx.json"
MAX_REVERT_FILES = 200
CALIBRATION_DECISIONS = 1000
SUMMARY_OUTCOMES = ("promoted", "rolled_back", "awaiting_promotion", "awaiting_review", "deployed_staging")
# The summary vocabulary says "awaiting_review"; the Ledger calls the same state "human_review".
LEDGER_OUTCOME_ALIASES = {"awaiting_review": "human_review"}
CANARY_OUTCOMES = frozenset({"promoted", "rolled_back", "awaiting_promotion"})
ROLLOUT_KEYS = frozenset(
    {
        "canary_percent",
        "bake_minutes",
        "max_error_ratio",
        "max_p95_ms",
        "min_requests",
        "synthetic_rps",
        "promotion",
    }
)

_CLOSING_ISSUE = re.compile(
    r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|implement(?:s|ed)?)\b:?\s+#(\d+)\b"
)
_REVERT_TRAILER = re.compile(r"(?mi)^[ \t]*RiskGate-Revert-Of:[ \t]*!(\d+)\b")
_SEMVER_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_TRAILING_NUMBER = re.compile(r"(\d+)\s*$")

T = TypeVar("T")
Version = tuple[int, int, int]

log = logging.getLogger(__name__)


class CliError(Exception):
    """A user-facing failure: logged without a traceback, exit code 1."""


# --------------------------------------------------------------------------- small helpers


def _env(name: str) -> str | None:
    return os.environ.get(name, "").strip() or None


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _read_text(path: str | Path, what: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise CliError(f"{what} {path} does not exist") from None
    except OSError as exc:
        raise CliError(f"cannot read {what} {path}: {exc}") from exc


def _read_json(path: str | Path, what: str) -> Any:
    try:
        return json.loads(_read_text(path, what))
    except json.JSONDecodeError as exc:
        raise CliError(f"{what} {path} is not valid JSON: {exc}") from exc


def _read_object(path: str | Path, what: str) -> dict:
    data = _read_json(path, what)
    if not isinstance(data, dict):
        raise CliError(f"{what} {path} must contain a JSON object")
    return data


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _write_json(path: Path, data: Any) -> Path:
    return _write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _dotenv(pairs: Iterable[tuple[str, object]]) -> str:
    return "".join(f"{key}={'' if value is None else value}\n" for key, value in pairs)


def _ratio_text(value: float) -> str:
    return f"{float(value):.4f}".rstrip("0").rstrip(".")


def _attempt(what: str, action: Callable[[], T], default: T) -> T:
    """Run a remote step; on a GitLab error log a warning and return ``default``."""
    try:
        return action()
    except GitLabError as exc:
        log.warning("%s failed: %s", what, exc)
        return default


# --------------------------------------------------------------------------- environment and clients


@dataclass(frozen=True)
class CiEnv:
    """The GitLab CI variables RiskGate reads (all optional; commands check what they need)."""

    project: str | None
    mr_iid: int | None
    base_sha: str | None
    sha: str | None
    pipeline_id: str | None
    pipeline_url: str | None
    project_url: str | None
    default_branch: str

    @classmethod
    def load(cls, config: Config) -> CiEnv:
        path = config.gitlab.project_path.strip()
        project_url = _env("CI_PROJECT_URL")
        if project_url is None and path:
            project_url = f"{config.gitlab.url.rstrip('/')}/{path}"
        return cls(
            project=_env("CI_PROJECT_ID") or path or None,
            mr_iid=_int_or_none(_env("CI_MERGE_REQUEST_IID")),
            base_sha=_env("CI_MERGE_REQUEST_DIFF_BASE_SHA"),
            sha=_env("CI_COMMIT_SHA"),
            pipeline_id=_env("CI_PIPELINE_ID"),
            pipeline_url=_env("CI_PIPELINE_URL"),
            project_url=project_url.rstrip("/") if project_url else None,
            default_branch=_env("CI_DEFAULT_BRANCH") or "main",
        )

    def link(self, suffix: str) -> str | None:
        return f"{self.project_url}/-/{suffix}" if self.project_url else None

    def require_project(self) -> str:
        if self.project is None:
            raise CliError("CI_PROJECT_ID is not set and .riskgate/config.yml has no gitlab.project_path")
        return self.project


def _dry_run(args: argparse.Namespace) -> bool:
    return bool(args.dry_run) or dry_run_from_env()


def _gitlab(args: argparse.Namespace, config: Config, prefer: Literal["pat", "job"] = "pat") -> GitLabClient:
    return GitLabClient.from_ci_env(prefer, dry_run=_dry_run(args), default_base_url=config.gitlab.url)


def _writes_enabled(client: GitLabClient) -> bool:
    """True when write calls should be made: for real, or logged by a dry-run client."""
    return client.can_write or client.dry_run


# --------------------------------------------------------------------------- notes, MRs and decisions


def issue_iid_from_description(text: str | None) -> int | None:
    """The first issue closed by an MR description (``Closes #7``, ``Fixes #7``, ...)."""
    match = _CLOSING_ISSUE.search(text or "")
    return int(match.group(1)) if match else None


class NoteAuthorTrust:
    """Decides whether a note's author may speak for RiskGate.

    Semantic reviews and report notes steer autonomy, and anyone can comment on a public MR. Only
    project members with at least Developer access (the PAT owner and the flow's service account) or
    usernames listed in ``RISKGATE_TRUSTED_AUTHORS`` are trusted.
    """

    def __init__(self, client: GitLabClient, project: Project | None, allowlist: Iterable[str] = ()) -> None:
        self._client = client
        self._project = project
        self._allowlist = {name.strip().lower() for name in allowlist if name.strip()}
        self._members: dict[int, bool] = {}

    @classmethod
    def from_env(cls, client: GitLabClient, project: Project | None) -> NoteAuthorTrust:
        return cls(client, project, os.environ.get(TRUSTED_AUTHORS_ENV, "").split(","))

    def __call__(self, note: Mapping[str, Any]) -> bool:
        author = note.get("author")
        author = author if isinstance(author, dict) else {}
        username = str(author.get("username") or "")
        if username.lower() in self._allowlist:
            return True
        user_id = _int_or_none(author.get("id"))
        if user_id is None or self._project is None:
            return False
        if user_id not in self._members:
            self._members[user_id] = self._is_developer(self._project, user_id, username)
        return self._members[user_id]

    def _is_developer(self, project: Project, user_id: int, username: str) -> bool:
        try:
            member = self._client.get_member(project, user_id)
        except GitLabError as exc:
            log.warning(
                "cannot check the access level of %s, ignoring their notes: %s", username or user_id, exc
            )
            return False
        level = member.get("access_level") if member else None
        trusted = isinstance(level, int) and level >= DEVELOPER_ACCESS_LEVEL
        if not trusted:
            log.warning(
                "ignoring RiskGate notes by %s: not a project member with Developer access",
                username or user_id,
            )
        return trusted


def semantic_verdicts(
    notes: Iterable[Mapping[str, Any]], trust: Callable[[Mapping[str, Any]], bool], mr_iid: int | None = None
) -> list[SemanticVerdict]:
    """Valid semantic reviews by trusted authors, in the order of ``notes`` (newest first)."""
    verdicts = []
    for note in notes:
        if not note_has_marker(note, SEMANTIC_MARKER) or not trust(note):
            continue
        verdict = parse_semantic_note(str(note.get("body")))
        if verdict is None:
            continue
        if mr_iid is not None and verdict.mr_iid is not None and verdict.mr_iid != mr_iid:
            continue
        verdicts.append(verdict)
    return verdicts


def find_semantic_verdict(
    client: GitLabClient,
    project: Project,
    mr_iid: int,
    sha: str | None,
    *,
    trust: Callable[[Mapping[str, Any]], bool],
    wait_seconds: float,
    poll_seconds: float = SEMANTIC_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> SemanticVerdict | None:
    """Wait up to ``wait_seconds`` for the review of ``sha``; else the newest review; else None."""
    deadline = clock() + max(wait_seconds, 0.0)
    newest: SemanticVerdict | None = None
    while True:
        try:
            verdicts = semantic_verdicts(client.list_mr_notes(project, mr_iid), trust, mr_iid)
        except GitLabError as exc:
            log.warning("reading the notes of !%s failed: %s", mr_iid, exc)
            if exc.status in (401, 403, 404):
                return newest
            verdicts = []
        match = next((verdict for verdict in verdicts if sha and verdict.sha == sha), None)
        if match is not None:
            return match
        newest = verdicts[0] if verdicts else newest
        remaining = deadline - clock()
        if remaining <= 0:
            if newest is not None:
                log.info("no semantic review of %s yet; using the newest review (of %s)", sha, newest.sha)
            return newest
        log.info("waiting for the semantic review of %s (%.0f s left)", sha, remaining)
        sleep(min(poll_seconds, remaining))


def _valid_decision(decision: Decision | None) -> Decision | None:
    if decision is not None and decision.autonomy not in DECISION_LEVELS:
        log.warning("ignoring a decision with unknown autonomy %r", decision.autonomy)
        return None
    return decision


def report_decision(
    notes: Iterable[Mapping[str, Any]], trust: Callable[[Mapping[str, Any]], bool]
) -> Decision | None:
    """The decision in the newest trusted RiskGate report note."""
    for note in notes:
        if note_has_marker(note, REPORT_MARKER) and trust(note):
            decision = _valid_decision(parse_report_note(str(note.get("body"))))
            if decision is not None:
                return decision
    return None


def find_decision(
    client: GitLabClient,
    ledger: LedgerClient | None,
    project: Project,
    mr_iid: int,
    trust: Callable[[Mapping[str, Any]], bool],
) -> tuple[Decision | None, str]:
    """An MR's recorded decision and where it came from: the Ledger, else the report note."""
    if ledger is not None and ledger.enabled:
        record = ledger.get_decision(mr_iid)
        if record is not None:
            try:
                decision = _valid_decision(Decision.from_dict(record))
            except ValueError as exc:
                log.warning("the Ledger record of !%s is not a decision: %s", mr_iid, exc)
            else:
                if decision is not None:
                    return decision, "ledger"
    notes = _attempt(f"reading the notes of !{mr_iid}", lambda: client.list_mr_notes(project, mr_iid), [])
    decision = report_decision(notes, trust)
    return (decision, "report note") if decision is not None else (None, "none")


def merged_mr_for_commit(client: GitLabClient, project: Project, sha: str) -> dict | None:
    """The merged MR that produced ``sha`` (preferring the one whose merge or squash commit it is)."""
    mrs = _attempt(f"finding the MR of {sha}", lambda: client.mrs_for_commit(project, sha), [])
    merged = [mr for mr in mrs if mr.get("state") == "merged"]
    exact = [mr for mr in merged if sha in (mr.get("merge_commit_sha"), mr.get("squash_commit_sha"))]
    candidates = exact or merged
    return candidates[0] if candidates else None


def label_autonomy(labels: Iterable[str]) -> str | None:
    for label in labels:
        if isinstance(label, str) and label.startswith(DECISION_LABEL_PREFIX):
            level = label[len(DECISION_LABEL_PREFIX) :]
            if level in DECISION_LEVELS:
                return level
    return None


# --------------------------------------------------------------------------- verified revert (SPEC 5.2)


def revert_targets(description: str | None) -> set[int]:
    """MR numbers named by ``RiskGate-Revert-Of: !N`` trailers."""
    return {int(number) for number in _REVERT_TRAILER.findall(description or "")}


def verify_revert(
    client: GitLabClient,
    project: Project,
    mr: Mapping[str, Any],
    *,
    ledger: LedgerClient | None = None,
    head_sha: str | None = None,
) -> tuple[bool, str]:
    """True only if ``mr`` exactly restores the files of a merged MR that was rolled back.

    ``head_sha`` is the revert MR's commit to check (default: the MR's ``sha``).
    """
    targets = revert_targets(str(mr.get("description") or ""))
    if not targets:
        return False, "the MR description has no 'RiskGate-Revert-Of: !N' trailer"
    if len(targets) > 1:
        return (
            False,
            f"the MR description names several reverted MRs ({', '.join(f'!{n}' for n in sorted(targets))})",
        )
    original_iid = targets.pop()
    revert_iid = _int_or_none(mr.get("iid"))
    if original_iid == revert_iid:
        return False, "an MR cannot revert itself"
    head = head_sha or mr.get("sha")
    if revert_iid is None or not head:
        return False, "the revert MR's iid or head commit is unknown"
    try:
        return _verify_revert_of(client, project, revert_iid, str(head), original_iid, ledger)
    except GitLabError as exc:
        return False, f"cannot verify the revert of !{original_iid}: {exc}"


def _verify_revert_of(
    client: GitLabClient,
    project: Project,
    revert_iid: int,
    head: str,
    original_iid: int,
    ledger: LedgerClient | None,
) -> tuple[bool, str]:
    original = client.get_mr(project, original_iid)
    if original.get("state") != "merged":
        return False, f"!{original_iid} is not merged (state: {original.get('state')})"
    merge_sha = original.get("merge_commit_sha") or original.get("squash_commit_sha")
    if not merge_sha:
        return False, f"the merge commit of !{original_iid} is unknown"
    rolled_back, evidence = _rollback_evidence(client, project, original_iid, ledger)
    if not rolled_back:
        return False, evidence
    revert_files = _changed_paths(client.get_mr_changes(project, revert_iid))
    original_files = _changed_paths(client.get_mr_changes(project, original_iid))
    if revert_files != original_files:
        return False, _file_set_mismatch(revert_files, original_files, original_iid)
    if not original_files or len(original_files) > MAX_REVERT_FILES:
        return False, f"!{original_iid} changed {len(original_files)} files; expected 1 to {MAX_REVERT_FILES}"
    parents = client.get_commit(project, str(merge_sha)).get("parent_ids") or []
    if not parents:
        return False, f"the merge commit {str(merge_sha)[:12]} of !{original_iid} has no parent"
    before_ref = str(parents[0])
    for path in sorted(original_files):
        expected = client.get_file_bytes(project, path, before_ref)
        actual = client.get_file_bytes(project, path, head)
        if expected != actual:
            return False, _content_mismatch(path, expected, actual, original_iid)
    return True, (
        f"verified revert of !{original_iid}: {evidence}; {len(original_files)} files restored to "
        f"their content before the merge ({before_ref[:12]})"
    )


def _rollback_evidence(
    client: GitLabClient, project: Project, original_iid: int, ledger: LedgerClient | None
) -> tuple[bool, str]:
    if ledger is not None and ledger.enabled:
        record = ledger.get_decision(original_iid)
        if record is not None:
            outcome = record.get("outcome")
            if outcome == "rolled_back":
                return True, f"the Ledger outcome of !{original_iid} is rolled_back"
            return False, f"the Ledger outcome of !{original_iid} is {outcome}, not rolled_back"
    mention = re.compile(rf"(?<![\w/!])!{original_iid}(?!\d)")
    for issue in client.list_issues(project, labels=INCIDENT_LABEL, state="all"):
        if mention.search(str(issue.get("description") or "")):
            return True, f"incident #{issue.get('iid')} reports the rollback of !{original_iid}"
    return (
        False,
        f"no evidence that !{original_iid} was rolled back (no Ledger record, no {INCIDENT_LABEL} issue)",
    )


def _changed_paths(diffs: Iterable[Mapping[str, Any]]) -> set[str]:
    return {
        path
        for diff in diffs
        for path in (diff.get("old_path"), diff.get("new_path"))
        if isinstance(path, str) and path
    }


def _file_set_mismatch(revert_files: set[str], original_files: set[str], original_iid: int) -> str:
    extra = sorted(revert_files - original_files)
    missing = sorted(original_files - revert_files)
    parts = []
    if extra:
        parts.append(f"also changes {', '.join(extra[:5])}")
    if missing:
        parts.append(f"does not touch {', '.join(missing[:5])}")
    return f"not a pure revert of !{original_iid}: it {' and '.join(parts)}"


def _content_mismatch(path: str, expected: bytes | None, actual: bytes | None, original_iid: int) -> str:
    if expected is None:
        return f"{path} did not exist before !{original_iid}, so the revert must delete it"
    if actual is None:
        return f"{path} existed before !{original_iid}, so the revert must restore it"
    return f"{path} differs from its content before !{original_iid}"


# --------------------------------------------------------------------------- feature inputs


def _coverage(path: str | Path | None, what: str = "coverage report") -> float | None:
    if not path:
        return None
    file = Path(path)
    if not file.is_file():
        log.info("%s %s not found", what, file)
        return None
    pct = coverage_from_cobertura(file)
    if pct is None:
        log.warning("%s %s has no line-rate", what, file)
    return pct


def _sbom(path: str | Path | None, what: str = "SBOM") -> list[Component] | None:
    if not path:
        return None
    file = Path(path)
    if not file.is_file():
        log.info("%s %s not found", what, file)
        return None
    try:
        return load_sbom(file)
    except ValueError as exc:
        log.warning("ignoring %s: %s", what, exc)
        return None


def count_fix_attempts(base: str, head: str, cwd: str | Path = ".") -> int:
    """Commits in ``base..head`` whose message carries the ``RiskGate-Fix-Attempt:`` trailer (0 on errors)."""
    if any(not ref or ref.startswith("-") for ref in (base, head)):
        log.warning("not counting fix attempts: invalid revisions %r..%r", base, head)
        return 0
    command = ["git", "log", "--format=%B%x00", f"{base}..{head}", "--"]
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, check=False)
    except OSError as exc:
        log.warning("not counting fix attempts: cannot run git: %s", exc)
        return 0
    if result.returncode != 0:
        log.warning("not counting fix attempts: %s", result.stderr.decode("utf-8", errors="replace").strip())
        return 0
    messages = result.stdout.decode("utf-8", errors="replace").split("\x00")
    return sum(1 for message in messages if FIX_ATTEMPT_TRAILER in message)


def _semantic_file(path: str | None) -> SemanticVerdict | None:
    if not path:
        return None
    if not Path(path).is_file():
        log.warning("semantic review %s not found; scoring without it", path)
        return None
    try:
        return validate_verdict(_read_json(path, "semantic review"))
    except ValueError as exc:
        log.warning("ignoring the semantic review in %s: %s", path, exc)
        return None


def write_outputs(decision: Decision, out_dir: Path, features: Features | None = None) -> None:
    """``decision.json``, ``report.md``, ``riskgate.env`` and ``rollout.json`` (plus ``features.json``)."""
    _write_json(out_dir / "decision.json", decision.to_dict())
    _write_text(out_dir / "report.md", to_markdown(decision))
    _write_text(out_dir / "riskgate.env", to_dotenv(decision))
    _write_json(out_dir / "rollout.json", decision.rollout)
    if features is not None:
        _write_json(out_dir / "features.json", to_json(features))
    log.info(
        "RiskGate decision: score %.3f -> %s (canary %s%%, promotion %s); outputs in %s",
        decision.score,
        decision.autonomy,
        decision.rollout.get("canary_percent"),
        decision.rollout.get("promotion"),
        out_dir,
    )


# --------------------------------------------------------------------------- features / score / explain


def cmd_features(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    if args.diff_file:
        diff = _read_text(args.diff_file, "diff file")
    elif args.base:
        diff = git_diff(args.base, args.head)
    else:
        raise CliError("features needs --base SHA (git diff BASE...HEAD) or --diff-file FILE")
    inputs = FeatureInputs(
        changes=parse_unified_diff(diff),
        reports=load_security_reports(args.reports_dir),
        coverage_pct=_coverage(args.coverage),
        baseline_coverage_pct=_coverage(args.baseline_coverage, "baseline coverage report"),
        sbom=_sbom(args.sbom),
        baseline_sbom=_sbom(args.baseline_sbom, "baseline SBOM"),
        fix_attempts=args.fix_attempts,
    )
    features = compute_features(inputs, policy)
    _write_json(Path(args.out), to_json(features))
    log.info("features of %d changed files written to %s", len(features.changed_files), args.out)
    return EXIT_OK


def cmd_score(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    try:
        features = from_json(_read_object(args.features, "features file"))
    except ValueError as exc:
        raise CliError(f"{args.features}: {exc}") from exc
    if args.trust:
        features = apply_area_trust(features, area_trust_from_api(_read_object(args.trust, "trust file")))
    context = _read_object(args.context, "context file") if args.context else {}
    decision = decide(features, policy, _semantic_file(args.semantic), context)
    write_outputs(decision, Path(args.out_dir))
    return EXIT_OK


def cmd_explain(args: argparse.Namespace) -> int:
    try:
        decision = Decision.from_dict(_read_object(args.decision, "decision file"))
    except ValueError as exc:
        raise CliError(f"{args.decision}: {exc}") from exc
    sys.stdout.write(to_markdown(decision))
    return EXIT_OK


# --------------------------------------------------------------------------- gate


def cmd_gate(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    policy = load_policy(args.policy)
    ci = CiEnv.load(config)
    if not ci.base_sha or not ci.sha:
        raise CliError(
            "the gate runs in merge request pipelines: CI_MERGE_REQUEST_DIFF_BASE_SHA and CI_COMMIT_SHA are required"
        )
    changes = parse_unified_diff(git_diff(ci.base_sha, ci.sha))
    out_dir = Path(args.out_dir)
    with ExitStack() as stack:
        client = stack.enter_context(_gitlab(args, config, "pat"))
        artifacts = stack.enter_context(_gitlab(args, config, "job"))
        ledger = None if args.no_ledger else stack.enter_context(LedgerClient.from_env(config))
        trust = NoteAuthorTrust.from_env(client, ci.project)
        baseline_coverage, baseline_sbom = _download_baselines(artifacts, ci, out_dir / "baseline")
        mr = _fetch_mr(client, ci)
        verified, revert_check = _check_revert(client, ci, mr, ledger)
        inputs = FeatureInputs(
            changes=changes,
            reports=load_security_reports(args.reports_dir),
            coverage_pct=_coverage(args.coverage),
            baseline_coverage_pct=baseline_coverage,
            sbom=_sbom(args.sbom),
            baseline_sbom=baseline_sbom,
            fix_attempts=count_fix_attempts(ci.base_sha, ci.sha),
            verified_revert=verified,
        )
        features = _with_area_trust(compute_features(inputs, policy), ledger)
        semantic = _gate_semantic(client, ci, trust, args.semantic_wait)
        decision = decide(features, policy, semantic, _gate_context(ci, mr, revert_check))
        write_outputs(decision, out_dir, features)
        _gate_remote(args, client, ledger, ci, decision)
    return EXIT_OK


def _download_baselines(
    client: GitLabClient, ci: CiEnv, folder: Path
) -> tuple[float | None, list[Component] | None]:
    """Coverage and image SBOM from the default branch's latest ``test`` and ``sbom:image`` jobs."""
    coverage_file = _download(client, ci, BASELINE_COVERAGE_JOB, BASELINE_COVERAGE_FILE, folder)
    sbom_file = _download(client, ci, BASELINE_SBOM_JOB, BASELINE_SBOM_FILE, folder)
    return (
        _coverage(coverage_file, "baseline coverage report"),
        _sbom(sbom_file, "baseline SBOM"),
    )


def _download(client: GitLabClient, ci: CiEnv, job: str, path: str, folder: Path) -> Path | None:
    if ci.project is None:
        return None
    project = ci.project
    data = _attempt(
        f"downloading the baseline {path} (job {job} on {ci.default_branch})",
        lambda: client.download_artifact(project, ci.default_branch, job, path),
        None,
    )
    if data is None:
        log.info("no baseline %s from job %s on %s", path, job, ci.default_branch)
        return None
    return _write_bytes(folder / Path(path).name, data)


def _write_bytes(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _fetch_mr(client: GitLabClient, ci: CiEnv) -> dict | None:
    if ci.project is None or ci.mr_iid is None:
        log.warning("CI_PROJECT_ID or CI_MERGE_REQUEST_IID is not set; skipping the merge request lookups")
        return None
    project, iid = ci.project, ci.mr_iid
    return _attempt(f"reading !{iid}", lambda: client.get_mr(project, iid), None)


def _check_revert(
    client: GitLabClient, ci: CiEnv, mr: dict | None, ledger: LedgerClient | None
) -> tuple[bool, str | None]:
    if mr is None or ci.project is None or not revert_targets(mr.get("description")):
        return False, None
    verified, reason = verify_revert(client, ci.project, mr, ledger=ledger, head_sha=ci.sha)
    if verified:
        log.info("revert check: %s", reason)
    else:
        log.warning("revert check failed: %s", reason)
    return verified, reason


def _with_area_trust(features: Features, ledger: LedgerClient | None) -> Features:
    if ledger is None or not ledger.enabled:
        log.info("Ledger not used; area trust falls back to the prior")
        return features
    return apply_area_trust(features, area_trust_from_api(ledger.area_trust(features.changed_files)))


def _gate_semantic(
    client: GitLabClient, ci: CiEnv, trust: NoteAuthorTrust, wait_seconds: float
) -> SemanticVerdict | None:
    if ci.project is None or ci.mr_iid is None:
        return None
    verdict = find_semantic_verdict(
        client, ci.project, ci.mr_iid, ci.sha, trust=trust, wait_seconds=wait_seconds
    )
    if verdict is None:
        log.warning("no semantic review found; it is scored as neutral (0.5)")
    return verdict


def _gate_context(ci: CiEnv, mr: Mapping[str, Any] | None, revert_check: str | None) -> dict:
    mr = mr or {}
    issue_iid = issue_iid_from_description(mr.get("description"))
    context = {
        "project_id": ci.project,
        "mr_iid": ci.mr_iid,
        "issue_iid": issue_iid,
        "sha": ci.sha,
        "pipeline_id": ci.pipeline_id,
        "pipeline_url": ci.pipeline_url,
        "mr_url": mr.get("web_url") or (ci.link(f"merge_requests/{ci.mr_iid}") if ci.mr_iid else None),
        "issue_url": ci.link(f"issues/{issue_iid}") if issue_iid else None,
        "created_at": _utc_now(),
        "revert_check": revert_check,
    }
    return {key: value for key, value in context.items() if value is not None}


def _gate_remote(
    args: argparse.Namespace, client: GitLabClient, ledger: LedgerClient | None, ci: CiEnv, decision: Decision
) -> None:
    """Steps 9 to 11: publish, enforce and record. They need a token that can write."""
    if not _writes_enabled(client):
        log.warning(
            "no GitLab write token (RISKGATE_GITLAB_TOKEN): the decision is computed but not published, "
            "enforced or recorded"
        )
        return
    if ci.project is None or ci.mr_iid is None:
        log.warning("CI_PROJECT_ID or CI_MERGE_REQUEST_IID is not set; nothing to publish")
        return
    if not args.no_publish:
        _publish(client, ci.project, ci.mr_iid, decision)
    if not args.no_enforce:
        _enforce(client, ci.project, ci.mr_iid, ci.sha or "", decision)
    if ledger is not None:
        _record(ledger, decision, dry_run=client.dry_run)


def _publish(client: GitLabClient, project: str, iid: int, decision: Decision) -> None:
    _attempt(
        "posting the RiskGate report",
        lambda: client.upsert_mr_note(project, iid, REPORT_MARKER, to_markdown(decision)),
        None,
    )
    keep = f"{DECISION_LABEL_PREFIX}{decision.autonomy}"
    others = [f"{DECISION_LABEL_PREFIX}{level}" for level in DECISION_LEVELS if level != decision.autonomy]
    _attempt(
        f"setting the label {keep}",
        lambda: client.update_mr_labels(project, iid, add=[keep], remove=others),
        None,
    )


def _enforce(client: GitLabClient, project: str, iid: int, sha: str, decision: Decision) -> None:
    if decision.autonomy in ("hands-off", "supervised"):
        if _attempt("setting auto-merge", lambda: client.set_auto_merge(project, iid, sha), None) is not None:
            log.info("auto-merge set on !%s at %s", iid, sha[:12])
        return
    notes = _attempt(f"reading the notes of !{iid}", lambda: client.list_mr_notes(project, iid), None)
    if notes is None:
        return
    if first_note_with_marker(notes, REVIEW_MARKER) is not None:
        log.info("a human review was already requested on !%s", iid)
        return
    _attempt(
        "requesting a human review",
        lambda: client.create_mr_note(project, iid, review_request(decision)),
        None,
    )


def review_request(decision: Decision) -> str:
    """The note posted once on an ``assisted`` MR."""
    rules = [
        rule for rule in decision.fired_rules if rule.effect.startswith(("autonomy=assisted", "escalate"))
    ]
    reasons = [f"- `{rule.name}`: {_one_line(rule.reason)}" for rule in rules] or [
        f"- The risk score {decision.score:.3f} is in the assisted band."
    ]
    return "\n".join(
        [
            REVIEW_MARKER,
            "### RiskGate: human review required",
            "",
            f"This merge request is **ASSISTED** (score {decision.score:.3f}). RiskGate will not auto-merge it, "
            "and every production rollout step will be manual.",
            "",
            *reasons,
            "",
            "A maintainer should review the change and the RiskGate report, then merge it by hand.",
            "",
        ]
    )


def _record(ledger: LedgerClient, decision: Decision, *, dry_run: bool) -> None:
    payload = decision.to_dict()
    if decision.autonomy == "assisted":
        payload["outcome"] = "human_review"
    if dry_run:
        log.info("dry run: would record the decision for !%s in the Ledger", decision.context.get("mr_iid"))
        return
    if ledger.record_decision(payload) is not None:
        log.info("decision recorded in the Ledger")


# --------------------------------------------------------------------------- rollout-plan


def cmd_rollout_plan(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    policy = load_policy(args.policy)
    ci = CiEnv.load(config)
    sha = args.sha or ci.sha
    with ExitStack() as stack:
        client = stack.enter_context(_gitlab(args, config, "pat"))
        ledger = stack.enter_context(LedgerClient.from_env(config))
        mr = merged_mr_for_commit(client, ci.project, sha) if ci.project and sha else None
        plan = build_rollout_plan(policy, config, client, ledger, ci.project, mr)
    _write_text(Path(args.out), _render_child_pipeline(plan))
    log.info("child pipeline for %s rollout written to %s", plan["autonomy"], args.out)
    if args.env_out:
        _write_text(Path(args.env_out), _plan_dotenv(plan))
    return EXIT_OK


def build_rollout_plan(
    policy: Policy,
    config: Config,
    client: GitLabClient,
    ledger: LedgerClient | None,
    project: Project | None,
    mr: Mapping[str, Any] | None,
) -> dict:
    """The plan handed to ``pipeline_gen.render_child_pipeline`` (SPEC 5.1 ``rollout-plan``)."""
    mr_iid = _int_or_none((mr or {}).get("iid"))
    if mr is None or mr_iid is None or project is None:
        log.warning("no merged MR found for this commit; rolling out as supervised")
        autonomy, score, rollout, issue_iid = "supervised", NEUTRAL_SCORE, None, None
    else:
        trust = NoteAuthorTrust.from_env(client, project)
        autonomy, score, rollout, issue_iid = _decision_for_rollout(
            client, ledger, project, mr, mr_iid, trust
        )
    if rollout is None or not set(rollout) >= ROLLOUT_KEYS:
        rollout = rollout_for(score, autonomy, policy)
    return {
        "autonomy": autonomy,
        "rollout": dict(rollout),
        "mr_iid": mr_iid,
        "issue_iid": issue_iid,
        "score": score,
        "image": os.environ.get("RISKGATE_IMAGE", ""),
        "gcp_enabled": _gcp_enabled(config),
        "chaos_fault_rate": _chaos_fault_rate(),
        "version": os.environ.get("RISKGATE_VERSION", ""),
    }


def _decision_for_rollout(
    client: GitLabClient,
    ledger: LedgerClient | None,
    project: Project,
    mr: Mapping[str, Any],
    mr_iid: int,
    trust: NoteAuthorTrust,
) -> tuple[str, float, dict | None, int | None]:
    issue_iid = issue_iid_from_description(mr.get("description"))
    decision, source = find_decision(client, ledger, project, mr_iid, trust)
    if decision is not None:
        log.info("!%s: %s (score %.3f) from the %s", mr_iid, decision.autonomy, decision.score, source)
        return (
            decision.autonomy,
            decision.score,
            decision.rollout,
            _int_or_none(decision.context.get("issue_iid")) or issue_iid,
        )
    autonomy = label_autonomy(mr.get("labels") or [])
    if autonomy is None:
        log.warning(
            "!%s has no recorded decision and no %s label; rolling out as supervised",
            mr_iid,
            DECISION_LABEL_PREFIX,
        )
        autonomy = "supervised"
    else:
        log.info("!%s: %s from its label (default rollout at score %.1f)", mr_iid, autonomy, NEUTRAL_SCORE)
    return autonomy, NEUTRAL_SCORE, None, issue_iid


def _gcp_enabled(config: Config) -> bool:
    value = _env("RISKGATE_GCP_ENABLED")
    return env_flag(value) if value is not None else config.gcp.enabled


def _chaos_fault_rate() -> float | None:
    value = _env("RISKGATE_CHAOS_CANARY_FAULT_RATE")
    if value is None:
        return None
    try:
        rate = float(value)
    except ValueError:
        rate = -1.0
    if not 0.0 <= rate <= 1.0:
        log.warning("ignoring RISKGATE_CHAOS_CANARY_FAULT_RATE=%r: expected a number in [0, 1]", value)
        return None
    return rate


def _render_child_pipeline(plan: dict) -> str:
    try:
        pipeline_gen = importlib.import_module("riskgate.pipeline_gen")
    except ImportError as exc:
        raise CliError(f"cannot render the child pipeline: {exc}") from exc
    try:
        return str(pipeline_gen.render_child_pipeline(plan))
    except ValueError as exc:  # pipeline_gen.PlanError: the plan was rejected
        raise CliError(f"cannot render the child pipeline: {exc}") from exc


def _plan_dotenv(plan: Mapping[str, Any]) -> str:
    rollout = plan["rollout"]
    return _dotenv(
        [
            ("RISKGATE_AUTONOMY", plan["autonomy"]),
            ("RISKGATE_SCORE", f"{float(plan['score']):.3f}"),
            ("RISKGATE_CANARY_PERCENT", int(rollout["canary_percent"])),
            ("RISKGATE_BAKE_MINUTES", int(rollout["bake_minutes"])),
            ("RISKGATE_MAX_ERROR_RATIO", _ratio_text(rollout["max_error_ratio"])),
            ("RISKGATE_PROMOTION", rollout["promotion"]),
            ("RISKGATE_MR_IID", plan["mr_iid"]),
            ("RISKGATE_ISSUE_IID", plan["issue_iid"]),
        ]
    )


# --------------------------------------------------------------------------- release-prep


def latest_version(tag_names: Iterable[str]) -> Version | None:
    """The highest ``vX.Y.Z`` tag (other tags are ignored)."""
    versions = [match.groups() for name in tag_names if (match := _SEMVER_TAG.match(name.strip()))]
    return max(((int(a), int(b), int(c)) for a, b, c in versions), default=None)


def next_version(current: Version | None, change_type: str | None, title: str) -> Version:
    """``v0.1.0`` first; then major if the MR title says "breaking", minor for features, else patch."""
    if current is None:
        return (0, 1, 0)
    major, minor, patch = current
    if "breaking" in (title or "").lower():
        return (major + 1, 0, 0)
    if change_type == "feature":
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)


def cmd_release_prep(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    ci = CiEnv.load(config)
    project = ci.require_project()
    with ExitStack() as stack:
        client = stack.enter_context(_gitlab(args, config, "pat"))
        ledger = stack.enter_context(LedgerClient.from_env(config))
        try:
            tags = client.list_tags(project, search="^v")
        except GitLabError as exc:
            raise CliError(f"cannot list tags, so the next version is unknown: {exc}") from exc
        current = latest_version(str(tag.get("name", "")) for tag in tags)
        mr = merged_mr_for_commit(client, project, ci.sha) if ci.sha else None
        verdict, decision = _release_inputs(client, ledger, project, mr)
        mr_iid = _int_or_none((mr or {}).get("iid"))
        ledger_link = ledger.decision_url(mr_iid) if mr_iid is not None else None
    version = next_version(
        current, verdict.change_type if verdict else None, str((mr or {}).get("title") or "")
    )
    text = ".".join(str(part) for part in version)
    tag = f"v{text}"
    out_dir = Path(args.out_dir)
    _write_text(out_dir / "release.env", _dotenv([("RISKGATE_VERSION", text), ("RISKGATE_TAG", tag)]))
    notes = release_notes(tag, mr, verdict, decision, _env("RISKGATE_IMAGE_DIGEST"), ledger_link)
    _write_text(out_dir / "notes.md", notes)
    log.info("next release: %s (previous: %s)", tag, "v" + ".".join(map(str, current)) if current else "none")
    return EXIT_OK


def _release_inputs(
    client: GitLabClient, ledger: LedgerClient, project: Project, mr: Mapping[str, Any] | None
) -> tuple[SemanticVerdict | None, Decision | None]:
    mr_iid = _int_or_none((mr or {}).get("iid"))
    if mr_iid is None:
        log.warning("no merged MR found for this commit; releasing as a patch")
        return None, None
    trust = NoteAuthorTrust.from_env(client, project)
    notes = _attempt(f"reading the notes of !{mr_iid}", lambda: client.list_mr_notes(project, mr_iid), [])
    verdicts = semantic_verdicts(notes, trust, mr_iid)
    decision, _ = find_decision(client, ledger, project, mr_iid, trust)
    return (verdicts[0] if verdicts else None), decision


def release_notes(
    tag: str,
    mr: Mapping[str, Any] | None,
    verdict: SemanticVerdict | None,
    decision: Decision | None,
    image_digest: str | None,
    ledger_link: str | None = None,
) -> str:
    lines = [f"## {tag}", ""]
    if mr:
        title = _one_line(str(mr.get("title") or "")) or "merge request"
        lines += [f"**[!{mr.get('iid')} {title}]({mr.get('web_url', '')})**", ""]
    else:
        lines += ["Release of the default branch.", ""]
    note = (verdict.release_note if verdict else "") or (str(mr.get("title") or "") if mr else "")
    if note:
        lines += [_one_line(note), ""]
    if decision is not None:
        rollout = decision.rollout
        line = (
            f"RiskGate decision: score {decision.score:.3f} → **{decision.autonomy}** "
            f"(canary {rollout.get('canary_percent', 'n/a')}%, bake {rollout.get('bake_minutes', 'n/a')} min, "
            f"promotion {rollout.get('promotion', 'n/a')})"
        )
        lines += [f"{line} · [Autonomy Ledger]({ledger_link})" if ledger_link else line, ""]
    if image_digest:
        lines += [f"Container image digest: `{image_digest}`", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- summarize / ledger-outcome


def _ledger_outcome(outcome: str) -> str:
    return LEDGER_OUTCOME_ALIASES.get(outcome, outcome)


def cmd_summarize(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    ci = CiEnv.load(config)
    project = ci.require_project()
    sha = args.sha or ci.sha
    with ExitStack() as stack:
        client = stack.enter_context(_gitlab(args, config, "pat"))
        ledger = stack.enter_context(LedgerClient.from_env(config))
        if args.mr is not None:
            mr = _attempt(f"reading !{args.mr}", lambda: client.get_mr(project, args.mr), None)
        else:
            mr = merged_mr_for_commit(client, project, sha) if sha else None
        mr_iid = _int_or_none((mr or {}).get("iid"))
        if mr is None or mr_iid is None:
            log.warning(
                "cannot find the merge request (pass --mr, or --sha of a merge commit); nothing to summarize"
            )
            return EXIT_OK
        trust = NoteAuthorTrust.from_env(client, project)
        decision, _ = find_decision(client, ledger, project, mr_iid, trust)
        context_issue = _int_or_none(decision.context.get("issue_iid")) if decision else None
        issue_iid = context_issue or issue_iid_from_description(mr.get("description"))
        links = summary_links(
            ci, mr, issue_iid, decision, args.outcome, args.env_url, args.release, ledger, sha
        )
        _post_summary(client, project, mr_iid, issue_iid, decision, args.outcome, links)
        if _dry_run(args):
            log.info(
                "dry run: would set the Ledger outcome of !%s to %s", mr_iid, _ledger_outcome(args.outcome)
            )
        else:
            ledger.update_outcome(
                mr_iid, _ledger_outcome(args.outcome), OUTCOMES.get(args.outcome, ""), links, args.release
            )
    return EXIT_OK


def summary_links(
    ci: CiEnv,
    mr: Mapping[str, Any],
    issue_iid: int | None,
    decision: Decision | None,
    outcome: str,
    env_url: str | None,
    release: str | None,
    ledger: LedgerClient,
    sha: str | None,
) -> dict[str, str]:
    """Evidence links keyed by stage (``plan`` ... ``govern``) plus extra links."""
    mr_url = str(mr.get("web_url") or "")
    project_url = ci.project_url or (
        mr_url.split("/-/merge_requests/")[0] if "/-/merge_requests/" in mr_url else None
    )
    mr_pipeline = decision.context.get("pipeline_url") if decision else None
    candidates: dict[str, str | None] = {
        "plan": f"{project_url}/-/issues/{issue_iid}" if project_url and issue_iid else None,
        "create": mr_url or None,
        "verify": mr_pipeline,
        "package": ci.pipeline_url,
        "secure": mr_pipeline,
        "release": f"{project_url}/-/releases/{quote(release, safe='')}" if project_url and release else None,
        "configure": f"{project_url}/-/blob/{sha}/{POLICY_REPO_PATH}" if project_url and sha else None,
        "monitor": ci.pipeline_url if outcome in CANARY_OUTCOMES else None,
        "govern": ledger.decision_url(int(mr["iid"])) if ledger.enabled else None,
        "environment": env_url,
    }
    return {key: str(value) for key, value in candidates.items() if value}


def _post_summary(
    client: GitLabClient,
    project: Project,
    mr_iid: int,
    issue_iid: int | None,
    decision: Decision | None,
    outcome: str,
    links: dict[str, str],
) -> None:
    if issue_iid is None:
        log.info("!%s does not close an issue (no 'Closes #N'); skipping the summary note", mr_iid)
        return
    if decision is None:
        log.warning("no recorded decision for !%s; skipping the summary note on #%s", mr_iid, issue_iid)
        return
    if not _writes_enabled(client):
        log.warning(
            "no GitLab write token (RISKGATE_GITLAB_TOKEN); skipping the summary note on #%s", issue_iid
        )
        return
    body = summary_markdown(decision, outcome, links)
    if _attempt(
        f"posting the summary on #{issue_iid}",
        lambda: client.upsert_issue_note(project, issue_iid, SUMMARY_MARKER, body),
        None,
    ):
        log.info("summary posted on #%s", issue_iid)


def cmd_ledger_outcome(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    outcome = _ledger_outcome(args.outcome)
    with LedgerClient.from_env(config) as ledger:
        if not ledger.enabled:
            raise CliError("no Ledger URL: set RISKGATE_LEDGER_URL or urls.ledger_production in the config")
        if _dry_run(args):
            log.info("dry run: would set the Ledger outcome of !%s to %s", args.mr, outcome)
            return EXIT_OK
        if ledger.update_outcome(args.mr, outcome, args.detail or "") is None:
            log.error("the Ledger outcome of !%s was not updated", args.mr)
            return EXIT_ERROR
    log.info("Ledger outcome of !%s is now %s", args.mr, outcome)
    return EXIT_OK


# --------------------------------------------------------------------------- incident


def cmd_incident(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    ci = CiEnv.load(config)
    project = ci.require_project()
    analysis = _optional_analysis(args.analysis)
    with ExitStack() as stack:
        client = stack.enter_context(_gitlab(args, config, "pat"))
        ledger = stack.enter_context(LedgerClient.from_env(config))
        mr = _attempt(f"reading !{args.mr}", lambda: client.get_mr(project, args.mr), None) or {}
        issue = _create_incident_issue(client, project, args, mr)
        _record_rollback(ledger, args, issue)
        if issue is None:
            return EXIT_ERROR
        incident_iid = _int_or_none(issue.get("iid"))
        flow = _start_incident_flow(client, project, args, incident_iid) if args.start_flow else None
        if incident_iid is None:  # dry run: nothing was created
            return EXIT_OK
        evidence = incident_evidence(args.mr, mr, args.revision, args.reason, analysis, flow, ci.project_url)
        _attempt(
            "posting the incident evidence",
            lambda: client.create_issue_note(project, incident_iid, evidence),
            None,
        )
    sys.stdout.write(f"{incident_iid}\n")
    return EXIT_OK


def _optional_analysis(path: str | None) -> Any:
    """The canary analysis is evidence only: a missing or broken file must not block the incident."""
    if not path:
        return None
    try:
        return _read_json(path, "analysis file")
    except CliError as exc:
        log.warning("%s; opening the incident without it", exc)
        return None


def _create_incident_issue(
    client: GitLabClient, project: str, args: argparse.Namespace, mr: Mapping[str, Any]
) -> dict | None:
    if not _writes_enabled(client):
        log.error("cannot open the incident issue: RISKGATE_GITLAB_TOKEN (a PAT with api scope) is required")
        return None
    title = _one_line(f"Production canary of !{args.mr} rolled back: {mr.get('title') or args.revision}")[
        :250
    ]
    try:
        issue = client.create_issue(
            project,
            title,
            incident_description(args.mr, mr, args.revision, args.reason),
            labels=(INCIDENT_LABEL, TRACKING_LABEL),
            issue_type="incident",
        )
    except GitLabError as exc:
        log.error("cannot open the incident issue: %s", exc)
        return None
    log.info("incident #%s opened for !%s", issue.get("iid"), args.mr)
    return issue


def _record_rollback(ledger: LedgerClient, args: argparse.Namespace, issue: Mapping[str, Any] | None) -> None:
    if _dry_run(args):
        log.info("dry run: would set the Ledger outcome of !%s to rolled_back", args.mr)
        return
    links = {"incident": str(issue["web_url"])} if issue and issue.get("web_url") else None
    ledger.update_outcome(args.mr, "rolled_back", _one_line(args.reason), links)


def incident_goal(incident_iid: int | None, mr_iid: int, revision: str, reason: str) -> str:
    """The JSON goal the incident flow parses (``kind: riskgate-incident``)."""
    return json.dumps(
        {
            "kind": "riskgate-incident",
            "incident_iid": incident_iid,
            "mr_iid": mr_iid,
            "revision": revision,
            "environment": "production",
            "reason": reason,
        }
    )


def _start_incident_flow(
    client: GitLabClient, project: str, args: argparse.Namespace, incident_iid: int | None
) -> dict | None:
    consumer = _env("RISKGATE_INCIDENT_FLOW_CONSUMER_ID")
    if consumer is None:
        log.warning("RISKGATE_INCIDENT_FLOW_CONSUMER_ID is not set; not starting the incident flow")
        return None
    match = _TRAILING_NUMBER.search(consumer)  # also accepts gid://gitlab/Ai::Catalog::ItemConsumer/<n>
    consumer_id = int(match.group(1)) if match else consumer
    goal = incident_goal(incident_iid, args.mr, args.revision, _one_line(args.reason))
    flow = _attempt("starting the incident flow", lambda: client.start_flow(project, consumer_id, goal), None)
    if flow is not None:
        log.info("incident flow started (workflow %s)", flow.get("id"))
    return flow


def incident_description(mr_iid: int, mr: Mapping[str, Any], revision: str, reason: str) -> str:
    """Issue body; ``!N`` and ``revision: X`` are parsed by the incident flow and the revert check."""
    title = _one_line(str(mr.get("title") or ""))
    return "\n".join(
        [
            f"RiskGate rolled back the production canary of !{mr_iid}{f' ({title})' if title else ''}.",
            "",
            f"- merge request: !{mr_iid}",
            f"- revision: {_one_line(revision)}",
            "- environment: production",
            f"- reason: {_one_line(reason)}",
            "",
            "The RiskGate incident flow investigates and, when a revert is the remedy, opens a revert MR "
            "that the gate fast-tracks only after verifying it.",
        ]
    )


def incident_evidence(
    mr_iid: int,
    mr: Mapping[str, Any],
    revision: str,
    reason: str,
    analysis: Any,
    flow: Mapping[str, Any] | None,
    project_url: str | None,
) -> str:
    lines = [
        INCIDENT_MARKER,
        "### RiskGate incident evidence",
        "",
        f"- **Merge request:** !{mr_iid} {_one_line(str(mr.get('title') or ''))}".rstrip(),
        f"- **Canary revision:** `{_one_line(revision).replace('`', '')}`",
        f"- **Reason:** {_one_line(reason)}",
    ]
    if isinstance(analysis, dict):
        if analysis.get("status"):
            lines.append(f"- **Canary verdict:** {_one_line(str(analysis['status']))}")
        reasons = analysis.get("reasons")
        if isinstance(reasons, list):
            lines += [f"  - {_one_line(str(item))}" for item in reasons[:20]]
    if flow is not None:
        workflow = flow.get("id")
        session = f"{project_url}/-/automate/agent-sessions/{workflow}" if project_url and workflow else None
        lines.append(
            f"- **Incident flow:** started ([session {workflow}]({session}))"
            if session
            else "- **Incident flow:** started"
        )
    if analysis is not None:
        lines += [
            "",
            "<details><summary>Canary analysis</summary>",
            "",
            "```json",
            fenced_json(analysis),
            "```",
            "",
            "</details>",
        ]
    return "\n".join([*lines, ""])


# --------------------------------------------------------------------------- calibrate


def cmd_calibrate(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    policy = load_policy(args.policy)
    with LedgerClient.from_env(config) as ledger:
        if not ledger.enabled:
            raise CliError("calibration reads the Ledger: set RISKGATE_LEDGER_URL or urls.ledger_production")
        decisions = ledger.list_decisions(limit=CALIBRATION_DECISIONS)
    proposed, rationale = propose(decisions, policy)
    policy_text = _proposed_policy_text(_read_text(args.policy, "policy file"), proposed)
    out_dir = Path(args.out_dir)
    _write_text(out_dir / "proposed-policy.yml", policy_text)
    _write_text(out_dir / "rationale.md", rationale)
    if proposed is None:
        log.info(
            "calibration proposes no policy change (%d decisions read); see %s",
            len(decisions),
            out_dir / "rationale.md",
        )
        return EXIT_OK
    new_threshold = proposed["thresholds"]["hands_off_below"]
    log.info(
        "calibration proposes hands_off_below %.2f -> %.2f", policy.thresholds.hands_off_below, new_threshold
    )
    if args.open_mr:
        _open_calibration_mr(args, config, policy, policy_text, rationale, new_threshold)
    return EXIT_OK


def _proposed_policy_text(current_text: str, proposed: dict | None) -> str:
    if proposed is None:
        return current_text
    try:
        return update_policy_text(current_text, proposed)
    except ValueError as exc:
        log.warning(
            "cannot edit the policy text in place (%s); writing a re-serialized policy without comments", exc
        )
        return dump_policy(proposed)


def _open_calibration_mr(
    args: argparse.Namespace,
    config: Config,
    policy: Policy,
    policy_text: str,
    rationale: str,
    threshold: float,
) -> None:
    ci = CiEnv.load(config)
    project = ci.require_project()
    with _gitlab(args, config, "pat") as client:
        if not _writes_enabled(client):
            raise CliError("--open-mr needs RISKGATE_GITLAB_TOKEN (a personal access token with api scope)")
        branch = f"riskgate/calibration-{datetime.now(UTC):%Y-%m-%d}"
        title = (
            f"RiskGate calibration: hands_off_below {policy.thresholds.hands_off_below:.2f} → {threshold:.2f}"
        )
        action = {"action": "update", "file_path": POLICY_REPO_PATH, "content": policy_text}
        try:
            client.create_commit(project, branch, title, [action], start_branch=ci.default_branch)
            mr = client.create_mr(
                project, branch, ci.default_branch, title, rationale, labels=(TRACKING_LABEL,)
            )
        except GitLabError as exc:
            raise CliError(f"cannot open the calibration MR from {branch}: {exc}") from exc
    if mr.get("web_url"):
        sys.stdout.write(f"{mr['web_url']}\n")
    log.info("calibration MR opened from %s; the self-modification rule makes it assisted", branch)


# --------------------------------------------------------------------------- config


def cmd_config_export(args: argparse.Namespace) -> int:
    for key, value in load_config(args.config).export_env().items():
        sys.stdout.write(f"export {key}={shlex.quote(value)}\n")
    return EXIT_OK


def cmd_config_get(args: argparse.Namespace) -> int:
    try:
        value = load_config(args.config).get(args.key)
    except KeyError:
        raise CliError(f"unknown config key {args.key!r} (use dotted keys such as gcp.region)") from None
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif is_dataclass(value) and not isinstance(value, type):
        text = json.dumps(asdict(value))
    else:
        text = str(value)
    sys.stdout.write(f"{text}\n")
    return EXIT_OK


# --------------------------------------------------------------------------- parser and entry point


def _add_global_flags(parser: argparse.ArgumentParser, *, with_defaults: bool) -> None:
    """Global flags work before or after the command; only the top-level parser sets defaults."""

    def default(value: Any) -> Any:
        return value if with_defaults else argparse.SUPPRESS

    parser.add_argument(
        "--policy", default=default(DEFAULT_POLICY_PATH), help="policy file (default: %(default)s)"
    )
    parser.add_argument(
        "--config", default=default(DEFAULT_CONFIG_PATH), help="config file (default: %(default)s)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=default(False),
        help="no GitLab or Ledger writes; log them instead",
    )
    parser.add_argument("-v", "--verbose", action="count", default=default(0), help="debug logging")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="riskgate", description="Risk-adaptive autonomy for GitLab merge requests."
    )
    _add_global_flags(parser, with_defaults=True)
    common = argparse.ArgumentParser(add_help=False)
    _add_global_flags(common, with_defaults=False)
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(
        name: str, handler: Callable[[argparse.Namespace], int], help_text: str
    ) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, parents=[common], help=help_text, description=help_text)
        sub.set_defaults(handler=handler)
        return sub

    features = command("features", cmd_features, "Compute the hard features of a change.")
    features.add_argument("--base", help="base revision: the diff is git diff BASE...HEAD")
    features.add_argument("--head", default="HEAD", help="head revision (default: %(default)s)")
    features.add_argument("--diff-file", help="read a unified diff from this file instead of running git")
    features.add_argument("--reports-dir", default=".", help="directory with gl-*-report.json files")
    features.add_argument("--coverage", help="Cobertura coverage XML of this change")
    features.add_argument("--baseline-coverage", help="Cobertura coverage XML of the default branch")
    features.add_argument("--sbom", help="CycloneDX SBOM of this change")
    features.add_argument("--baseline-sbom", help="CycloneDX SBOM of the default branch")
    features.add_argument("--fix-attempts", type=int, default=0, help="fix attempts made by the flow so far")
    features.add_argument("--out", required=True, help="features JSON to write")

    score = command("score", cmd_score, "Score features into a decision and write the gate outputs.")
    score.add_argument("--features", required=True, help="features JSON from 'riskgate features'")
    score.add_argument("--semantic", help="semantic review JSON (riskgate-semantic)")
    score.add_argument("--trust", help="Ledger /api/trust response JSON")
    score.add_argument("--context", help="decision context JSON")
    score.add_argument("--out-dir", default="riskgate-out", help="output directory (default: %(default)s)")

    gate = command("gate", cmd_gate, "Run the full merge request gate in CI.")
    gate.add_argument("--reports-dir", default=".", help="directory with gl-*-report.json files")
    gate.add_argument(
        "--coverage", default="coverage.xml", help="Cobertura coverage XML (default: %(default)s)"
    )
    gate.add_argument("--sbom", default=BASELINE_SBOM_FILE, help="image SBOM (default: %(default)s)")
    gate.add_argument(
        "--semantic-wait",
        type=float,
        default=300.0,
        help="seconds to wait for the semantic review of this commit",
    )
    gate.add_argument("--out-dir", default="riskgate-out", help="output directory (default: %(default)s)")
    gate.add_argument("--no-publish", action="store_true", help="do not post the report note or set labels")
    gate.add_argument("--no-enforce", action="store_true", help="do not set auto-merge or request a review")
    gate.add_argument(
        "--no-ledger", action="store_true", help="do not read area trust from or record in the Ledger"
    )

    plan = command("rollout-plan", cmd_rollout_plan, "Render the risk-proportional rollout child pipeline.")
    plan.add_argument("--sha", help="merge commit on the default branch (default: $CI_COMMIT_SHA)")
    plan.add_argument("--out", required=True, help="child pipeline YAML to write")
    plan.add_argument("--env-out", help="also write the plan as a dotenv file")

    release = command("release-prep", cmd_release_prep, "Compute the next version and release notes.")
    release.add_argument("--out-dir", default="release", help="output directory (default: %(default)s)")

    summarize = command(
        "summarize", cmd_summarize, "Post the delivery summary on the issue and update the Ledger."
    )
    summarize.add_argument("--outcome", required=True, choices=SUMMARY_OUTCOMES)
    summarize.add_argument("--sha", help="merge commit (default: $CI_COMMIT_SHA)")
    summarize.add_argument("--mr", type=int, help="merge request IID (instead of looking it up by commit)")
    summarize.add_argument("--env-url", help="environment URL to link")
    summarize.add_argument("--release", help="release tag to link")

    outcome = command("ledger-outcome", cmd_ledger_outcome, "Update a decision's outcome in the Ledger.")
    outcome.add_argument("--mr", type=int, required=True, help="merge request IID")
    outcome.add_argument(
        "--outcome", required=True, choices=sorted({*LEDGER_OUTCOMES, *LEDGER_OUTCOME_ALIASES})
    )
    outcome.add_argument("--detail", default="", help="free-text detail")

    incident = command("incident", cmd_incident, "Open an incident for a rolled-back canary.")
    incident.add_argument("--mr", type=int, required=True, help="merge request whose canary was rolled back")
    incident.add_argument("--revision", required=True, help="the rolled-back Cloud Run revision")
    incident.add_argument("--reason", required=True, help="why the canary was rolled back")
    incident.add_argument("--analysis", help="canary analysis JSON from 'riskgate-ops analyze'")
    incident.add_argument(
        "--start-flow", action="store_true", help="start the incident flow via the Flows API"
    )

    calibrate = command("calibrate", cmd_calibrate, "Propose a policy threshold change from Ledger outcomes.")
    calibrate.add_argument("--out-dir", default="calibration", help="output directory (default: %(default)s)")
    calibrate.add_argument("--open-mr", action="store_true", help="open an MR with the proposed policy")

    config = commands.add_parser("config", parents=[common], help="Print configuration values.")
    actions = config.add_subparsers(dest="config_action", required=True, metavar="ACTION")
    actions.add_parser("export", parents=[common], help="print 'export K=V' lines").set_defaults(
        handler=cmd_config_export
    )
    get = actions.add_parser("get", parents=[common], help="print one dotted value, e.g. gcp.region")
    get.add_argument("key")
    get.set_defaults(handler=cmd_config_get)

    explain = command("explain", cmd_explain, "Print the Markdown report of a decision.")
    explain.add_argument("--decision", required=True, help="decision JSON")
    return parser


class _StderrHandler(logging.Handler):
    """Writes to whatever ``sys.stderr`` is at emit time (CI runners and test harnesses swap it)."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            sys.stderr.write(self.format(record) + "\n")
        except Exception:  # logging must never break the command
            self.handleError(record)


def _configure_logging(verbosity: int) -> None:
    logger = logging.getLogger("riskgate")
    for handler in [h for h in logger.handlers if isinstance(h, _StderrHandler)]:
        logger.removeHandler(handler)
    handler = _StderrHandler()
    handler.setFormatter(logging.Formatter("riskgate %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if verbosity else logging.INFO)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point (``riskgate``). Returns the exit code: 0 ok, 1 failure, 2 usage error."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # --help or a usage error
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE
    _configure_logging(args.verbose)
    try:
        return int(args.handler(args))
    except (CliError, PolicyError, ConfigError, DiffError) as exc:
        log.error("%s", exc)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
