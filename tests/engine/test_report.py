from __future__ import annotations

import json

import pytest

from riskgate.policy import FEATURE_KEYS, Policy
from riskgate.report import (
    REPORT_MARKER,
    STAGES,
    SUMMARY_MARKER,
    parse_report_note,
    summary_markdown,
    to_dotenv,
    to_markdown,
)
from riskgate.scoring import Decision, decide
from riskgate.semantic import render_semantic_note, validate_verdict

from .helpers import features


@pytest.fixture
def decision(policy: Policy) -> Decision:
    feats = features(
        ["src/shop/cart.py", "tests/shop/test_cart.py"],
        values={"diff_size": 0.45, "files_changed": 0.08, "area_failure_rate": 0.2},
        findings=[{"category": "sast", "severity": "medium", "name": "x", "report": "r", "location": "l"}],
        new_components=["httpx-sse 0.4.0"],
        missing_inputs=["coverage"],
        ignored_findings=2,
    )
    context = {"project_id": "123", "mr_iid": 12, "sha": "abc", "created_at": "2026-10-10T12:00:00Z"}
    return decide(feats, policy, validate_verdict({"score": 0.2}), context)


def test_markdown_layout(decision: Decision) -> None:
    note = to_markdown(decision)
    lines = note.splitlines()
    assert lines[0] == REPORT_MARKER
    assert lines[1] == f"### RiskGate · score {decision.score:.3f} → **HANDS-OFF**"
    assert "No human needed" in note
    assert "**Rollout plan:** canary" in note
    assert "| Signal | Raw | Normalized | Weight | Contribution |" in note
    assert "**Fired rules:** none" in note
    assert "medium 1" in note and "2 pre-existing findings outside this change were not scored" in note
    assert "`httpx-sse 0.4.0`" in note and "license violations: none" in note
    assert "**Missing inputs:** coverage" in note
    assert "```json riskgate\n" in note
    assert len(note.encode("utf-8")) < 20_000


def test_contributions_table_is_sorted_by_contribution(decision: Decision) -> None:
    rows = [line for line in to_markdown(decision).splitlines() if line.startswith("| `")]
    contributions = [float(row.rsplit("|", 2)[1]) for row in rows]
    assert contributions == sorted(contributions, reverse=True)
    assert len(rows) == len(FEATURE_KEYS) + 1


def test_report_round_trip(decision: Decision) -> None:
    parsed = parse_report_note(to_markdown(decision))
    assert parsed == decision
    assert parsed is not None and parsed.to_dict() == decision.to_dict()


def test_report_parses_with_crlf(decision: Decision) -> None:
    assert parse_report_note(to_markdown(decision).replace("\n", "\r\n")) == decision


def test_fired_rules_and_missing_semantic_are_rendered(policy: Policy) -> None:
    decision = decide(features([".riskgate/policy.yml"]), policy, None)
    note = to_markdown(decision)
    assert "→ **ASSISTED**" in note
    assert "- `self-modification` (autonomy=assisted): The change edits RiskGate's own guardrails" in note
    assert "semantic (scored as neutral 0.5)" in note
    assert "A human must review and merge this MR" in note


def test_report_stays_under_size_limit(policy: Policy) -> None:
    many = [f"package-with-a-rather-long-name-{i} 1.0.{i}" for i in range(50)]
    violations = [{"component": f"gpl-{i}", "version": "1", "license": "GPL-3.0-only"} for i in range(50)]
    decision = decide(features(new_components=many, license_violations=violations), policy, None)
    note = to_markdown(decision)
    assert len(note.encode("utf-8")) < 20_000
    assert "and 40 more" in note
    assert parse_report_note(note) == decision


@pytest.mark.parametrize(
    "body",
    ["", "plain text", "```json riskgate\n{broken\n```", '```json riskgate\n{"schema": "other"}\n```'],
)
def test_parse_report_note_rejects_invalid(body: str) -> None:
    assert parse_report_note(body) is None


def test_semantic_block_is_not_a_report() -> None:
    note = render_semantic_note(validate_verdict({"score": 0.3}))
    assert parse_report_note(note) is None


def test_dotenv(decision: Decision) -> None:
    rollout = decision.rollout
    assert to_dotenv(decision) == (
        f"RISKGATE_SCORE={decision.score:.3f}\n"
        "RISKGATE_AUTONOMY=hands-off\n"
        f"RISKGATE_CANARY_PERCENT={rollout['canary_percent']}\n"
        f"RISKGATE_BAKE_MINUTES={rollout['bake_minutes']}\n"
        f"RISKGATE_MAX_ERROR_RATIO={rollout['max_error_ratio']}\n"
        "RISKGATE_PROMOTION=auto\n"
    )


def test_dotenv_number_formats(decision: Decision) -> None:
    decision.score = 0.2
    decision.rollout = {**decision.rollout, "max_error_ratio": 0.05, "canary_percent": 40.0}
    lines = dict(line.split("=", 1) for line in to_dotenv(decision).splitlines())
    assert lines["RISKGATE_SCORE"] == "0.200"
    assert lines["RISKGATE_MAX_ERROR_RATIO"] == "0.05"
    assert lines["RISKGATE_CANARY_PERCENT"] == "40"
    assert all('"' not in value and "'" not in value for value in lines.values())


def test_summary_markdown(decision: Decision) -> None:
    links = {
        "plan": "https://gitlab.com/g/p/-/issues/7#note_1",
        "create": "https://gitlab.com/g/p/-/merge_requests/12",
        "release": "https://gitlab.com/g/p/-/releases/v1.2.0",
        "mr": "https://gitlab.com/g/p/-/merge_requests/12",
        "pipeline": "https://gitlab.com/g/p/-/pipelines/99 (main)",
        "monitor": "",
    }
    note = summary_markdown(decision, "promoted", links)
    lines = note.splitlines()
    assert lines[0] == SUMMARY_MARKER
    assert "Promoted to production." in note
    stage_rows = [line for line in lines if line.startswith("| ") and not line.startswith("| Stage")]
    assert len(stage_rows) == len(STAGES) == 9
    assert sum(row.startswith("| ✓ ") for row in stage_rows) == 3
    assert (
        "| ✓ Plan | Planner agent posted the implementation plan on the issue | [evidence](https://gitlab.com/g/p/-/issues/7#note_1) |"
        in lines
    )
    assert "| Monitor |" in note and "| ✓ Monitor" not in note
    assert "[mr](https://gitlab.com/g/p/-/merge_requests/12)" in note
    assert "[pipeline](https://gitlab.com/g/p/-/pipelines/99%20%28main%29)" in note


def test_summary_unknown_outcome_and_no_links(decision: Decision) -> None:
    note = summary_markdown(decision, "abandoned", {})
    assert "Outcome: abandoned." in note
    assert "✓" not in note and "More links" not in note


def test_decision_json_in_note_is_valid_json(decision: Decision) -> None:
    note = to_markdown(decision)
    block = note.split("```json riskgate\n", 1)[1].split("\n```", 1)[0]
    assert json.loads(block)["schema"] == "riskgate.decision/v1"
