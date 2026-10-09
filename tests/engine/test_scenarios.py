"""End to end: realistic git diffs, scanner reports, SBOMs and coverage through features, scoring and report."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from riskgate.features import (
    FeatureInputs,
    compute_features,
    coverage_from_cobertura,
    from_json,
    load_security_reports,
    to_json,
)
from riskgate.policy import AUTONOMY_ORDER, Policy
from riskgate.report import REPORT_MARKER, parse_report_note, to_dotenv, to_markdown
from riskgate.scoring import Decision, decide
from riskgate.semantic import validate_verdict
from riskgate.supplychain import load_sbom

from .helpers import FIXTURES, load_diff

CONTEXT = {
    "project_id": "123",
    "mr_iid": 12,
    "issue_iid": 7,
    "sha": "abc",
    "created_at": "2026-10-10T12:00:00Z",
}


def run_gate(
    policy: Policy,
    diff: str,
    *,
    semantic: float | None,
    reports: str = "clean",
    sbom: str = "baseline",
    area_trust: dict[str, Any] | None = None,
    verified_revert: bool = False,
) -> Decision:
    """What ``riskgate gate`` does with its inputs, minus GitLab: features -> JSON -> decision."""
    inputs = FeatureInputs(
        changes=load_diff(diff),
        reports=load_security_reports(FIXTURES / "reports" / reports),
        coverage_pct=coverage_from_cobertura(FIXTURES / "coverage" / "coverage.xml"),
        baseline_coverage_pct=87.5,
        sbom=load_sbom(FIXTURES / "sbom" / f"{sbom}.cdx.json"),
        baseline_sbom=load_sbom(FIXTURES / "sbom" / "baseline.cdx.json"),
        area_trust={} if area_trust is None else area_trust,
        verified_revert=verified_revert,
    )
    features = from_json(json.loads(json.dumps(to_json(compute_features(inputs, policy)))))
    verdict = None if semantic is None else validate_verdict({"score": semantic, "summary": "review"})
    return decide(features, policy, verdict, CONTEXT)


def fired(decision: Decision) -> list[str]:
    return [rule.name for rule in decision.fired_rules]


def test_docs_only_change_is_hands_off(policy: Policy) -> None:
    decision = run_gate(policy, "docs_only", semantic=0.05)
    assert decision.autonomy == "hands-off"
    assert fired(decision) == ["docs-only"]
    assert decision.rollout["promotion"] == "auto"
    assert decision.areas == [".", "docs/guide"]


def test_small_feature_with_tests_is_hands_off(policy: Policy) -> None:
    decision = run_gate(policy, "small_feature", semantic=0.2)
    assert decision.band_autonomy == decision.autonomy == "hands-off"
    assert decision.score < policy.thresholds.hands_off_below
    assert fired(decision) == []
    assert decision.missing_inputs == []
    # A scanner finding in an untouched file and an image CVE in an unchanged package do not block it.
    assert decision.findings_summary["ignored"] == 2
    assert decision.rollout["canary_percent"] >= 35


def test_same_change_in_an_area_that_broke_production_loses_autonomy(policy: Policy) -> None:
    trusted = run_gate(
        policy, "small_feature", semantic=0.2, area_trust={"src/shop": {"successes": 12, "failures": 0}}
    )
    burned = run_gate(
        policy, "small_feature", semantic=0.2, area_trust={"src/shop": {"successes": 2, "failures": 2}}
    )
    assert trusted.autonomy == "hands-off"
    assert burned.autonomy == "supervised"
    assert burned.score > trusted.score
    assert burned.rollout["canary_percent"] < trusted.rollout["canary_percent"]
    assert burned.rollout["bake_minutes"] >= trusted.rollout["bake_minutes"]


def test_infrastructure_change_is_supervised(policy: Policy) -> None:
    decision = run_gate(policy, "infra_change", semantic=0.35)
    assert decision.autonomy == "supervised"
    assert fired(decision) == ["infrastructure"]
    assert decision.rollout["promotion"] == "manual"
    assert "sensitive_paths" in decision.top_drivers


def test_policy_edit_is_forced_to_assisted(policy: Policy) -> None:
    decision = run_gate(policy, "policy_edit", semantic=0.4)
    assert decision.band_autonomy != "assisted"  # the score alone would not have caught it
    assert decision.autonomy == "assisted"
    assert fired(decision) == ["self-modification"]
    assert decision.rollout["promotion"] == "manual_all"


def test_secret_is_assisted(policy: Policy) -> None:
    decision = run_gate(policy, "secret", semantic=0.3, reports="secret")
    assert decision.autonomy == "assisted"
    assert "secret-detected" in fired(decision)
    assert decision.findings_summary["secrets"] == 1
    assert decision.findings_summary["critical"] == 0


def test_weakened_tests_are_at_least_supervised(policy: Policy) -> None:
    decision = run_gate(policy, "tests_weakened", semantic=0.3)
    assert AUTONOMY_ORDER.index(decision.autonomy) >= AUTONOMY_ORDER.index("supervised")
    assert "tests-weakened" in fired(decision)
    assert next(c for c in decision.contributions if c.feature == "tests_weakened").value == 1.0


def test_disagreement_escalates(policy: Policy) -> None:
    calm = run_gate(policy, "tiny_change", semantic=0.1)
    alarmed = run_gate(policy, "tiny_change", semantic=0.9)
    assert calm.autonomy == "hands-off"
    assert alarmed.band_autonomy == "supervised"
    assert alarmed.autonomy == "assisted"
    assert fired(alarmed) == ["disagreement"]


def test_verified_revert_is_fast_tracked(policy: Policy) -> None:
    unverified = run_gate(policy, "revert", semantic=0.2)
    verified = run_gate(policy, "revert", semantic=0.2, verified_revert=True)
    assert unverified.autonomy == "supervised"  # code changed without tests
    assert verified.autonomy == "hands-off"
    assert fired(verified) == ["verified-revert"]


def test_license_violation_from_sbom_diff_is_assisted(policy: Policy) -> None:
    decision = run_gate(policy, "dependency_change", semantic=0.3, sbom="current")
    assert decision.autonomy == "assisted"
    assert fired(decision) == ["license-violation"]
    assert decision.supply_chain["license_violations"] == [
        {"component": "readline-gpl", "version": "6.2.4", "license": "GPL-3.0-only"}
    ]
    assert "readline-gpl 6.2.4" in decision.supply_chain["new_components"]
    contributions = {c.feature: c.value for c in decision.contributions}
    assert contributions["dependency_changes"] == 1.0
    assert contributions["new_dependencies"] == 0.6


def test_high_finding_in_the_change_is_supervised(policy: Policy) -> None:
    decision = run_gate(policy, "tiny_change", semantic=0.15, reports="sast_in_change")
    assert decision.autonomy == "supervised"
    assert fired(decision) == ["high-vulnerability"]
    assert decision.findings_summary["high"] == 1
    assert decision.top_drivers[0] == "vulnerabilities"


def test_missing_semantic_is_neutral_and_recorded(policy: Policy) -> None:
    with_review = run_gate(policy, "small_feature", semantic=0.2)
    without = run_gate(policy, "small_feature", semantic=None)
    assert without.semantic_score is None
    assert "semantic" in without.missing_inputs
    semantic = next(c for c in without.contributions if c.feature == "semantic_risk")
    assert semantic.value == 0.5 and semantic.contribution == 1.25
    assert without.hard_score == with_review.hard_score
    assert without.autonomy == "supervised"  # no review, no hands-off for a code change


@pytest.mark.parametrize(
    ("diff", "kwargs"),
    [
        ("docs_only", {"semantic": 0.05}),
        ("policy_edit", {"semantic": None}),
        ("dependency_change", {"semantic": 0.3, "sbom": "current"}),
        ("secret", {"semantic": 0.3, "reports": "secret"}),
    ],
)
def test_report_and_dotenv_round_trip(policy: Policy, diff: str, kwargs: dict[str, Any]) -> None:
    decision = run_gate(policy, diff, **kwargs)
    note = to_markdown(decision)
    assert note.startswith(REPORT_MARKER + "\n")
    assert parse_report_note(note) == decision
    assert len(note.encode("utf-8")) < 20_000
    env = dict(line.split("=", 1) for line in to_dotenv(decision).splitlines())
    assert env["RISKGATE_AUTONOMY"] == decision.autonomy
    assert float(env["RISKGATE_SCORE"]) == decision.score
    assert int(env["RISKGATE_CANARY_PERCENT"]) == decision.rollout["canary_percent"]
    assert env["RISKGATE_PROMOTION"] == decision.rollout["promotion"]


def test_rollout_scales_with_risk(policy: Policy) -> None:
    docs = run_gate(policy, "docs_only", semantic=0.05)
    secret = run_gate(policy, "secret", semantic=0.3, reports="secret")
    assert docs.rollout["canary_percent"] > secret.rollout["canary_percent"]
    assert docs.rollout["bake_minutes"] < secret.rollout["bake_minutes"]
    assert docs.rollout["max_error_ratio"] > secret.rollout["max_error_ratio"]


def test_fixtures_have_lf_line_endings() -> None:
    for path in Path(FIXTURES).rglob("*"):
        if path.is_file():
            assert b"\r\n" not in path.read_bytes(), path
