from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

import pytest

from riskgate.policy import FEATURE_KEYS, Policy
from riskgate.scoring import DECISION_SCHEMA, Decision, decide, effective_values, sigmoid
from riskgate.semantic import SemanticVerdict, validate_verdict

from .helpers import features

Mutation = Callable[[dict[str, Any]], None]


def _semantic(score: float) -> SemanticVerdict:
    return validate_verdict({"score": score})


def test_sigmoid() -> None:
    assert sigmoid(0) == 0.5
    assert sigmoid(2) == pytest.approx(1 / (1 + math.exp(-2)))
    assert sigmoid(-2) == pytest.approx(1 - sigmoid(2))
    assert sigmoid(1000) == 1.0
    assert sigmoid(-1000) == 0.0


def test_scores_follow_the_logistic_formula(policy: Policy) -> None:
    values = {"diff_size": 0.5, "files_changed": 0.2, "area_failure_rate": 0.2}
    decision = decide(features(values=values), policy, _semantic(0.3))
    hard_z = policy.bias + sum(policy.weights[key] * value for key, value in values.items())
    assert decision.hard_score == round(sigmoid(hard_z), 3)
    assert decision.score == round(sigmoid(hard_z + policy.weights["semantic_risk"] * 0.3), 3)
    assert decision.semantic_score == 0.3
    by_feature = {c.feature: c for c in decision.contributions}
    assert list(by_feature) == list(policy.weights)
    assert by_feature["diff_size"].contribution == round(policy.weights["diff_size"] * 0.5, 3)
    assert by_feature["semantic_risk"].raw == 0.3
    assert by_feature["semantic_risk"].contribution == 0.75


def test_missing_semantic_counts_as_neutral(policy: Policy) -> None:
    decision = decide(features(missing_inputs=["coverage"]), policy, None)
    assert decision.semantic_score is None
    assert decision.missing_inputs == ["coverage", "semantic"]
    semantic = next(c for c in decision.contributions if c.feature == "semantic_risk")
    assert (semantic.value, semantic.raw) == (0.5, None)
    assert decision.score == round(sigmoid(policy.bias + policy.weights["semantic_risk"] * 0.5), 3)
    assert decision.hard_score == round(sigmoid(policy.bias), 3)


def test_top_drivers(policy: Policy) -> None:
    values = {"diff_size": 0.9, "vulnerabilities": 0.5, "files_changed": 0.1, "fix_attempts": 0.4}
    decision = decide(features(values=values), policy, _semantic(0.0))
    assert decision.top_drivers == ["vulnerabilities", "diff_size", "fix_attempts"]
    assert decide(features(), policy, _semantic(0.0)).top_drivers == []


def test_band_without_rules(policy: Policy) -> None:
    decision = decide(features(values={"diff_size": 0.3}), policy, _semantic(0.1))
    assert decision.band_autonomy == decision.autonomy == "hands-off"
    assert decision.fired_rules == []
    assert decision.rollout["promotion"] == "auto"


def test_min_rule_lifts_a_hands_off_band(policy: Policy) -> None:
    decision = decide(features(["Dockerfile"]), policy, _semantic(0.05))
    assert decision.band_autonomy == "hands-off"
    assert decision.autonomy == "supervised"
    assert [(r.name, r.effect) for r in decision.fired_rules] == [
        ("infrastructure", "min_autonomy=supervised")
    ]
    assert decision.rollout["promotion"] == "manual"


def test_min_rule_never_lowers(policy: Policy) -> None:
    values = dict.fromkeys(FEATURE_KEYS, 1.0)
    decision = decide(features(["infra/main.tf"], values=values), policy, _semantic(1.0))
    assert decision.band_autonomy == "assisted"
    assert decision.autonomy == "assisted"


def test_exact_rules_override_and_take_the_maximum(policy: Policy) -> None:
    revert_of_policy = features([".riskgate/policy.yml"], verified_revert=True)
    decision = decide(revert_of_policy, policy, _semantic(0.0))
    assert {r.name for r in decision.fired_rules} == {"self-modification", "verified-revert"}
    assert decision.autonomy == "assisted"

    risky_revert = features(
        ["src/shop/cart.py"], values=dict.fromkeys(FEATURE_KEYS, 1.0), verified_revert=True
    )
    decision = decide(risky_revert, policy, _semantic(0.9))
    assert decision.band_autonomy == "assisted"
    assert decision.autonomy == "hands-off"


def test_disagreement_escalates_one_level(policy: Policy) -> None:
    decision = decide(features(values={"diff_size": 0.4}), policy, _semantic(0.95))
    assert decision.band_autonomy == "supervised"
    assert decision.autonomy == "assisted"
    [rule] = decision.fired_rules
    assert (rule.name, rule.effect) == ("disagreement", "escalate+1")
    assert "disagree by" in rule.reason


def test_disagreement_threshold_is_inclusive_despite_float_noise(
    make_policy: Callable[[Mutation], Policy],
) -> None:
    # 0.6 - 0.15 == 0.44999999999999996 in floating point; the gap must still count as 0.45.
    policy = make_policy(lambda raw: raw.update(bias=math.log(0.15 / 0.85)))
    decision = decide(features(values={}), policy, _semantic(0.6))
    assert decision.hard_score == 0.15
    assert [r.name for r in decision.fired_rules] == ["disagreement"]


def test_no_disagreement_without_semantic(policy: Policy) -> None:
    decision = decide(features(values=dict.fromkeys(FEATURE_KEYS, 1.0)), policy, None)
    assert "disagreement" not in [r.name for r in decision.fired_rules]


def test_exact_rule_overrides_disagreement(policy: Policy) -> None:
    decision = decide(features(["docs/guide.md"]), policy, _semantic(0.9))
    assert [r.name for r in decision.fired_rules] == ["disagreement", "docs-only"]
    assert decision.autonomy == "hands-off"


# --------------------------------------------------------------------------- conditions


def _rule_policy(make_policy: Callable[[Mutation], Policy], when: dict[str, Any]) -> Policy:
    def mutate(raw: dict[str, Any]) -> None:
        raw["hard_rules"] = [{"name": "probe", "when": when, "autonomy": "assisted", "reason": "probe"}]

    return make_policy(mutate)


@pytest.mark.parametrize(
    ("when", "overrides", "fires"),
    [
        ({"secrets_found": True}, {"secrets_found": True}, True),
        ({"secrets_found": True}, {}, False),
        ({"secrets_found": False}, {}, True),
        ({"min_severity": "high"}, {"max_severity": "critical"}, True),
        ({"min_severity": "high"}, {"max_severity": "high"}, True),
        ({"min_severity": "high"}, {"max_severity": "medium"}, False),
        ({"min_severity": "high"}, {"max_severity": None}, False),
        ({"min_severity": "info"}, {"max_severity": "unknown"}, False),
        ({"license_violation": True}, {"license_violations": [{"component": "x"}]}, True),
        ({"license_violation": True}, {}, False),
        ({"is_verified_revert": True}, {"verified_revert": True}, True),
        ({"is_verified_revert": True}, {}, False),
        ({"paths_match": ["infra/**"]}, {"changed_files": ["src/a.py", "infra/x.tf"]}, True),
        ({"paths_match": ["infra/**"]}, {"changed_files": ["src/a.py"]}, False),
        ({"only_paths_match": ["**/*.md"]}, {"changed_files": ["README.md", "docs/a.md"]}, True),
        ({"only_paths_match": ["**/*.md"]}, {"changed_files": ["README.md", "src/a.py"]}, False),
        ({"only_paths_match": ["**/*.md"]}, {"changed_files": []}, False),
        (
            {"feature_at_least": {"feature": "tests_weakened", "value": 0.5}},
            {"values": {"tests_weakened": 0.5}},
            True,
        ),
        (
            {"feature_at_least": {"feature": "tests_weakened", "value": 0.5}},
            {"values": {"tests_weakened": 0.4}},
            False,
        ),
        (
            {"secrets_found": True, "paths_match": ["src/**"]},
            {"secrets_found": True, "changed_files": ["docs/a"]},
            False,
        ),
        (
            {"secrets_found": True, "paths_match": ["src/**"]},
            {"secrets_found": True, "changed_files": ["src/a"]},
            True,
        ),
    ],
)
def test_conditions(
    make_policy: Callable[[Mutation], Policy], when: dict[str, Any], overrides: dict[str, Any], fires: bool
) -> None:
    policy = _rule_policy(make_policy, when)
    changed = overrides.pop("changed_files", ["src/shop/cart.py"])
    decision = decide(features(changed, **overrides), policy, _semantic(0.1))
    assert ([r.name for r in decision.fired_rules] == ["probe"]) is fires


@pytest.mark.parametrize(("semantic", "fires"), [(None, True), (0.2, False)])
def test_semantic_missing_condition(
    make_policy: Callable[[Mutation], Policy], semantic: float | None, fires: bool
) -> None:
    policy = _rule_policy(make_policy, {"semantic_missing": True})
    verdict = None if semantic is None else _semantic(semantic)
    decision = decide(features(), policy, verdict)
    assert ("probe" in [r.name for r in decision.fired_rules]) is fires


def test_feature_at_least_semantic_uses_effective_value(make_policy: Callable[[Mutation], Policy]) -> None:
    policy = _rule_policy(make_policy, {"feature_at_least": {"feature": "semantic_risk", "value": 0.5}})
    assert [r.name for r in decide(features(), policy, None).fired_rules] == ["probe"]
    assert decide(features(), policy, _semantic(0.2)).fired_rules == []


def test_effective_values_requires_every_feature() -> None:
    incomplete = features()
    del incomplete.values["coverage_drop"]
    with pytest.raises(ValueError, match="coverage_drop"):
        effective_values(incomplete, None)


# --------------------------------------------------------------------------- JSON


def test_to_dict_shape_and_round_trip(policy: Policy) -> None:
    feats = features(
        ["src/shop/cart.py"],
        findings=[
            {"category": "sast", "severity": "medium", "name": "x", "report": "r", "location": "l"},
            {
                "category": "secret_detection",
                "severity": "critical",
                "name": "s",
                "report": "r",
                "location": "l",
            },
        ],
        new_components=["httpx-sse 0.4.0"],
        ignored_findings=3,
    )
    context = {"project_id": "123", "mr_iid": 12, "sha": "abc", "created_at": "2026-10-10T12:00:00Z"}
    decision = decide(feats, policy, _semantic(0.3), context)
    document = json.loads(json.dumps(decision.to_dict()))
    assert list(document) == [
        "schema",
        "score",
        "hard_score",
        "semantic_score",
        "autonomy",
        "band_autonomy",
        "contributions",
        "fired_rules",
        "top_drivers",
        "missing_inputs",
        "areas",
        "findings_summary",
        "supply_chain",
        "rollout",
        "policy",
        "context",
    ]
    assert document["schema"] == DECISION_SCHEMA
    assert document["findings_summary"] == {
        "critical": 0,
        "high": 0,
        "medium": 1,
        "low": 0,
        "secrets": 1,
        "ignored": 3,
    }
    assert document["supply_chain"] == {"new_components": ["httpx-sse 0.4.0"], "license_violations": []}
    assert document["policy"] == {"version": 1, "sha256": policy.sha256}
    assert document["context"] == context
    assert set(document["rollout"]) == {
        "canary_percent",
        "bake_minutes",
        "max_error_ratio",
        "max_p95_ms",
        "min_requests",
        "synthetic_rps",
        "promotion",
    }
    assert set(document["contributions"][0]) == {"feature", "raw", "value", "weight", "contribution"}
    assert Decision.from_dict(document) == decision
    assert Decision.from_dict({**document, "id": "mr-12", "outcome": "pending"}) == decision


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"schema": "riskgate.decision/v2"},
        {"schema": DECISION_SCHEMA, "score": 0.1},
        {
            "schema": DECISION_SCHEMA,
            "score": "x",
            "hard_score": 0,
            "autonomy": "a",
            "rollout": {},
            "policy": {},
        },
    ],
)
def test_from_dict_rejects_invalid_documents(document: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Decision.from_dict(document)
