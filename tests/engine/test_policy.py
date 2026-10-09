from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from riskgate.policy import (
    AUTONOMY_ORDER,
    WEIGHT_KEYS,
    Policy,
    PolicyError,
    escalate,
    glob_match,
    load_policy,
    max_level,
    parse_policy,
)

Mutation = Callable[[dict[str, Any]], None]


# --------------------------------------------------------------------------- autonomy helpers


def test_autonomy_order() -> None:
    assert AUTONOMY_ORDER == ["hands-off", "supervised", "assisted"]


@pytest.mark.parametrize(
    ("level", "steps", "expected"),
    [
        ("hands-off", 1, "supervised"),
        ("supervised", 1, "assisted"),
        ("assisted", 1, "assisted"),
        ("hands-off", 2, "assisted"),
        ("assisted", -1, "supervised"),
        ("hands-off", -1, "hands-off"),
        ("supervised", 0, "supervised"),
    ],
)
def test_escalate(level: str, steps: int, expected: str) -> None:
    assert escalate(level, steps) == expected


def test_escalate_rejects_unknown_level() -> None:
    with pytest.raises(ValueError, match="unknown autonomy level 'blocked'"):
        escalate("blocked")


def test_max_level() -> None:
    assert max_level("hands-off") == "hands-off"
    assert max_level("hands-off", "assisted", "supervised") == "assisted"
    assert max_level("supervised", "hands-off") == "supervised"
    with pytest.raises(ValueError):
        max_level()
    with pytest.raises(ValueError):
        max_level("hands-off", "yolo")


# --------------------------------------------------------------------------- globs


@pytest.mark.parametrize(
    ("path", "pattern"),
    [
        ("README.md", "**/*.md"),
        ("docs/a/b.md", "**/*.md"),
        ("docs/guide.md", "docs/**"),
        ("infra/x/y.tf", "infra/**"),
        ("infra/main.tf", "infra/**"),
        ("migrations/0001.py", "**/migrations/**"),
        ("app/db/migrations/0001.py", "**/migrations/**"),
        ("Dockerfile", "Dockerfile"),
        (".gitlab-ci.yml", ".gitlab-ci.yml"),
        (".gitlab/duo/agent-config.yml", ".gitlab/duo/**"),
        ("src/riskgate/scoring.py", "src/**/*.py"),
        ("src/a.py", "src/**/*.py"),
        ("tests/test_x.py", "**/test_*.py"),
        ("test_x.py", "**/test_*.py"),
        ("requirements-dev.txt", "requirements*.txt"),
        ("a/b/c", "a/**/c"),
        ("a/c", "a/**/c"),
        ("src/a.py", "src/?.py"),
        ("src/a1.py", "src/a[0-9].py"),
        ("src/ab.py", "src/a[!0-9].py"),
        ("anything/at/all", "**"),
        ("./docs/x.md", "docs/**"),
        ("docs/x.md", "docs/"),
        ("file (1).md", "file (1).md"),
        ("a+b.txt", "a+b.txt"),
    ],
)
def test_glob_matches(path: str, pattern: str) -> None:
    assert glob_match(path, pattern)


@pytest.mark.parametrize(
    ("path", "pattern"),
    [
        ("infrastructure.md", "infra/**"),
        ("infra", "infra/**"),
        ("src/a/b.py", "src/*.py"),
        ("docs/x.md", "*.md"),
        ("README.mdx", "**/*.md"),
        ("sub/Dockerfile", "Dockerfile"),
        ("src/ab.py", "src/?.py"),
        ("src/a/.py", "src/a?.py"),
        ("src/a1.py", "src/a[!0-9].py"),
        ("x/migrations", "**/migrations/**"),
        ("xmigrations/a.py", "**/migrations/**"),
        ("src/riskgate/scoring.pyc", "src/riskgate/scoring.py"),
        ("docsx/a.md", "docs/**"),
    ],
)
def test_glob_rejects(path: str, pattern: str) -> None:
    assert not glob_match(path, pattern)


def test_glob_unclosed_bracket_is_literal() -> None:
    assert glob_match("a[b.txt", "a[b.txt")
    assert not glob_match("ab.txt", "a[b.txt")


# --------------------------------------------------------------------------- shipped policy


def test_shipped_policy_loads(policy: Policy, repo_root: Path) -> None:
    assert policy.version == 1
    assert policy.thresholds.hands_off_below == pytest.approx(0.30)
    assert policy.thresholds.assisted_at_or_above == pytest.approx(0.70)
    assert set(policy.weights) == set(WEIGHT_KEYS)
    assert [rule.name for rule in policy.hard_rules] == [
        "secret-detected",
        "critical-vulnerability",
        "license-violation",
        "self-modification",
        "infrastructure",
        "tests-weakened",
        "high-vulnerability",
        "verified-revert",
        "docs-only",
    ]
    data = (repo_root / ".riskgate" / "policy.yml").read_bytes().replace(b"\r\n", b"\n")
    assert policy.sha256 == hashlib.sha256(data).hexdigest()
    assert policy.flow.max_fix_attempts == 2
    assert policy.flow.plan_approval_on_risk == ("high",)
    assert policy.rollout.canary_percent.low_risk == 50
    assert policy.calibration.raise_step == pytest.approx(0.02)
    assert policy.slo.smoke_paths == ("/health", "/version", "/api/stats")


def test_rule_accessors(policy: Policy) -> None:
    infra = policy.rule("infrastructure")
    assert infra is not None and infra.effect == "min_autonomy=supervised"
    assert policy.rule("self-modification").effect == "autonomy=assisted"  # type: ignore[union-attr]
    assert policy.rule("nope") is None
    globs = policy.rule_globs("self-modification", "infrastructure")
    assert ".riskgate/**" in globs and "Dockerfile" in globs and "infra/**" in globs
    assert policy.rule("docs-only").globs == ("docs/**", "**/*.md")  # type: ignore[union-attr]


def test_band(policy: Policy) -> None:
    assert policy.band(0.0) == "hands-off"
    assert policy.band(0.299) == "hands-off"
    assert policy.band(0.30) == "supervised"
    assert policy.band(0.699) == "supervised"
    assert policy.band(0.70) == "assisted"
    assert policy.band(1.0) == "assisted"


def test_sha256_ignores_line_endings(tmp_path: Path, repo_root: Path) -> None:
    text = (repo_root / ".riskgate" / "policy.yml").read_bytes().replace(b"\r\n", b"\n")
    lf, crlf = tmp_path / "lf.yml", tmp_path / "crlf.yml"
    lf.write_bytes(text)
    crlf.write_bytes(text.replace(b"\n", b"\r\n"))
    assert load_policy(lf).sha256 == load_policy(crlf).sha256


def test_parse_policy_hashes_dicts_deterministically(policy_raw: dict[str, Any]) -> None:
    assert parse_policy(policy_raw).sha256 == parse_policy(policy_raw).sha256


# --------------------------------------------------------------------------- validation errors


def _parent(raw: dict[str, Any], path: str) -> tuple[Any, Any]:
    """The container holding the last segment of a dotted path (digits index lists), and that key."""
    *parents, leaf = path.split(".")
    node: Any = raw
    for key in parents:
        node = node[int(key)] if isinstance(node, list) else node[key]
    return node, int(leaf) if isinstance(node, list) else leaf


def _set(path: str, value: Any) -> Mutation:
    def mutate(raw: dict[str, Any]) -> None:
        node, key = _parent(raw, path)
        node[key] = value

    return mutate


def _delete(path: str) -> Mutation:
    def mutate(raw: dict[str, Any]) -> None:
        node, key = _parent(raw, path)
        del node[key]

    return mutate


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (_set("weights.diff_sise", 1.0), "weights: unknown key 'diff_sise'"),
        (_delete("weights.semantic_risk"), "weights: missing required key 'semantic_risk'"),
        (_set("weights.diff_size", -1), r"weights.diff_size: must be >= 0"),
        (_set("weights.diff_size", "high"), r"weights.diff_size: expected a finite number"),
        (_set("weights.diff_size", True), r"weights.diff_size: expected a finite number"),
        (_set("thresholds.hands_off_below", 0.8), "need 0 < hands_off_below < assisted_at_or_above < 1"),
        (_set("thresholds.hands_off_below", 0.0), "need 0 < hands_off_below < assisted_at_or_above < 1"),
        (_set("thresholds.assisted_at_or_above", 1.0), "need 0 < hands_off_below < assisted_at_or_above < 1"),
        (
            _set("thresholds.assisted_at_or_above", 0.30),
            "need 0 < hands_off_below < assisted_at_or_above < 1",
        ),
        (_set("thresholds.hands_on", 0.5), "thresholds: unknown key 'hands_on'"),
        (_set("hard_rules.0.max_autonomy", "supervised"), r"unknown key 'max_autonomy' \(a rule has name"),
        (_set("hard_rules.0.autonomy", "yolo"), r"hard_rules\[secret-detected\].autonomy: expected one of"),
        (_set("hard_rules.4.autonomy", "assisted"), r"needs exactly one effect"),
        (_delete("hard_rules.0.autonomy"), r"needs exactly one effect"),
        (_set("hard_rules.0.when", {"secrets_leaked": True}), r"unknown condition 'secrets_leaked'"),
        (_set("hard_rules.0.when", {}), r"needs at least one condition"),
        (_set("hard_rules.0.when", {"secrets_found": "yes"}), r"secrets_found: expected true or false"),
        (_set("hard_rules.1.when", {"min_severity": "severe"}), r"min_severity: expected one of"),
        (_set("hard_rules.3.when", {"paths_match": []}), r"paths_match: must not be empty"),
        (_set("hard_rules.3.when", {"paths_match": "infra/**"}), r"paths_match: expected a list of strings"),
        (
            _set("hard_rules.5.when", {"feature_at_least": {"feature": "vibes", "value": 0.5}}),
            r"feature_at_least.feature: expected one of",
        ),
        (
            _set("hard_rules.5.when", {"feature_at_least": {"feature": "tests_weakened", "value": 2}}),
            r"feature_at_least.value: must be <= 1",
        ),
        (_set("hard_rules.1.name", "secret-detected"), r"duplicate rule name 'secret-detected'"),
        (_set("hard_rules.0.name", "disagreement"), r"'disagreement' is reserved"),
        (_set("hard_rules.0.reason", ""), r"reason: expected a non-empty string"),
        (_set("hard_rules", {"a": 1}), r"hard_rules: expected a list of rules"),
        (_set("severity_weights.critical", 2), r"severity_weights.critical: must be <= 1"),
        (_delete("severity_weights.unknown"), r"missing required key 'unknown'"),
        (_set("disagreement.threshold", 0), r"disagreement.threshold: must be > 0"),
        (
            _set("rollout.canary_percent", {"low_risk": 80, "high_risk": 5}),
            r"canary_percent.low_risk: must be <= 50",
        ),
        (_set("rollout.max_error_ratio", {"low_risk": 0.05}), r"missing required key 'high_risk'"),
        (_set("rollout.synthetic_rps", 0), r"synthetic_rps: must be > 0"),
        (_set("rollout.max_p95_ms", 1.5), r"max_p95_ms: expected an integer"),
        (_set("flow.plan_approval_on_risk", ["extreme"]), r"plan_approval_on_risk\[0\]: expected one of"),
        (_set("calibration.min_decisions", 0), r"min_decisions: must be >= 1"),
        (_set("slo.smoke_paths", ["health"]), r"smoke_paths\[0\]: must start with '/'"),
        (_set("test_paths", ["tests/**", ""]), r"test_paths\[1\]: expected a non-empty string"),
        (_set("version", 2), r"unsupported policy version 2"),
        (_set("treshholds", {}), r"top level: unknown key 'treshholds'"),
        (_delete("slo"), r"top level: missing required key 'slo'"),
    ],
)
def test_validation_errors(policy_raw: dict[str, Any], mutation: Mutation, message: str) -> None:
    mutation(policy_raw)
    with pytest.raises(PolicyError, match=message):
        parse_policy(policy_raw, source="policy.yml")


def test_policy_error_is_value_error() -> None:
    assert issubclass(PolicyError, ValueError)


def test_load_policy_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="cannot read policy file"):
        load_policy(tmp_path / "absent.yml")


def test_load_policy_invalid_yaml(tmp_path: Path) -> None:
    path = tmp_path / "policy.yml"
    path.write_text("version: 1\nweights: [unclosed\n", encoding="utf-8")
    with pytest.raises(PolicyError, match="invalid YAML"):
        load_policy(path)


def test_load_policy_non_mapping(tmp_path: Path) -> None:
    path = tmp_path / "policy.yml"
    path.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(PolicyError, match=r"policy.yml: expected a mapping, got list"):
        load_policy(path)


def test_semantic_feature_allowed_in_feature_at_least(make_policy: Callable[[Mutation], Policy]) -> None:
    policy = make_policy(
        _set("hard_rules.5.when", {"feature_at_least": {"feature": "semantic_risk", "value": 0.9}})
    )
    assert policy.hard_rules[5].when == {"feature_at_least": {"feature": "semantic_risk", "value": 0.9}}


def test_glob_edge_syntax() -> None:
    assert glob_match("foo-x-bar", "foo**bar")
    assert not glob_match("foo/x/bar", "foo**bar")
    assert glob_match("]", "[]]")
    assert glob_match("a", "[!]]")


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (_set("hard_rules.0.name", 42), r"name: expected a non-empty string"),
        (_set("calibration.raise_step", 0), r"raise_step: must be > 0"),
    ],
)
def test_more_validation_errors(policy_raw: dict[str, Any], mutation: Mutation, message: str) -> None:
    mutation(policy_raw)
    with pytest.raises(PolicyError, match=message):
        parse_policy(policy_raw)
