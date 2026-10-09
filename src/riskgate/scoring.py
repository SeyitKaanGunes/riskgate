"""Scoring: a logistic score over weighted features, then the policy's rule precedence.

Precedence (docs/SPEC.md 3.2): band(score) -> disagreement escalation -> ``min_autonomy`` rules ->
``autonomy`` rules, where any exact rule overrides everything before it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from riskgate.features import SECRET_DETECTION, Features
from riskgate.policy import (
    FEATURE_KEYS,
    SEMANTIC_KEY,
    SEVERITY_RANK,
    HardRule,
    Policy,
    escalate,
    matches_any,
    max_level,
)
from riskgate.rollout import rollout_for
from riskgate.semantic import SemanticVerdict

DECISION_SCHEMA = "riskgate.decision/v1"
NEUTRAL_SEMANTIC_SCORE = 0.5
TOP_DRIVER_COUNT = 3
SUMMARY_SEVERITIES = ("critical", "high", "medium", "low")
DISAGREEMENT_RULE = "disagreement"


@dataclass
class Contribution:
    feature: str
    raw: object
    value: float
    weight: float
    contribution: float


@dataclass
class FiredRule:
    name: str
    effect: str  # "autonomy=assisted" | "min_autonomy=supervised" | "escalate+1"
    reason: str


@dataclass
class Decision:
    score: float
    hard_score: float
    semantic_score: float | None
    autonomy: str
    band_autonomy: str
    contributions: list[Contribution]
    fired_rules: list[FiredRule]
    top_drivers: list[str]
    missing_inputs: list[str]
    areas: list[str]
    rollout: dict
    policy_version: int
    policy_sha256: str
    context: dict = field(default_factory=dict)
    findings_summary: dict = field(default_factory=dict)
    supply_chain: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """The ``riskgate.decision/v1`` JSON document."""
        return {
            "schema": DECISION_SCHEMA,
            "score": self.score,
            "hard_score": self.hard_score,
            "semantic_score": self.semantic_score,
            "autonomy": self.autonomy,
            "band_autonomy": self.band_autonomy,
            "contributions": [asdict(item) for item in self.contributions],
            "fired_rules": [asdict(item) for item in self.fired_rules],
            "top_drivers": list(self.top_drivers),
            "missing_inputs": list(self.missing_inputs),
            "areas": list(self.areas),
            "findings_summary": dict(self.findings_summary),
            "supply_chain": dict(self.supply_chain),
            "rollout": dict(self.rollout),
            "policy": {"version": self.policy_version, "sha256": self.policy_sha256},
            "context": dict(self.context),
        }

    @staticmethod
    def from_dict(d: dict) -> Decision:
        """Rebuild a decision from its JSON (extra keys such as Ledger fields are ignored)."""
        if not isinstance(d, dict) or d.get("schema") != DECISION_SCHEMA:
            raise ValueError(f"not a {DECISION_SCHEMA} document")
        try:
            semantic = d.get("semantic_score")
            return Decision(
                score=float(d["score"]),
                hard_score=float(d["hard_score"]),
                semantic_score=None if semantic is None else float(semantic),
                autonomy=str(d["autonomy"]),
                band_autonomy=str(d.get("band_autonomy") or d["autonomy"]),
                contributions=[
                    Contribution(
                        feature=str(item["feature"]),
                        raw=item.get("raw"),
                        value=float(item["value"]),
                        weight=float(item["weight"]),
                        contribution=float(item["contribution"]),
                    )
                    for item in d.get("contributions") or []
                ],
                fired_rules=[
                    FiredRule(
                        name=str(item["name"]), effect=str(item["effect"]), reason=str(item.get("reason", ""))
                    )
                    for item in d.get("fired_rules") or []
                ],
                top_drivers=[str(item) for item in d.get("top_drivers") or []],
                missing_inputs=[str(item) for item in d.get("missing_inputs") or []],
                areas=[str(item) for item in d.get("areas") or []],
                rollout=dict(d["rollout"]),
                policy_version=int(d["policy"]["version"]),
                policy_sha256=str(d["policy"]["sha256"]),
                context=dict(d.get("context") or {}),
                findings_summary=dict(d.get("findings_summary") or {}),
                supply_chain=dict(d.get("supply_chain") or {}),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid {DECISION_SCHEMA} document: {exc!r}") from exc


def sigmoid(z: float) -> float:
    """Numerically stable logistic function."""
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    exp_z = math.exp(z)
    return exp_z / (1.0 + exp_z)


def decide(
    features: Features, policy: Policy, semantic: SemanticVerdict | None, context: dict | None = None
) -> Decision:
    values = effective_values(features, semantic)
    contributions = [
        Contribution(
            feature=key,
            raw=semantic.score if key == SEMANTIC_KEY and semantic else features.raw.get(key),
            value=round(values[key], 3),
            weight=weight,
            contribution=round(weight * values[key], 3),
        )
        for key, weight in policy.weights.items()
    ]
    hard_z = policy.bias + sum(policy.weights[key] * values[key] for key in FEATURE_KEYS)
    hard_score = round(sigmoid(hard_z), 3)
    score = round(sigmoid(hard_z + policy.weights[SEMANTIC_KEY] * values[SEMANTIC_KEY]), 3)
    band = policy.band(score)
    autonomy, fired_rules = _apply_rules(band, hard_score, features, values, policy, semantic)

    missing = list(features.missing_inputs)
    if semantic is None and "semantic" not in missing:
        missing.append("semantic")
    return Decision(
        score=score,
        hard_score=hard_score,
        semantic_score=semantic.score if semantic else None,
        autonomy=autonomy,
        band_autonomy=band,
        contributions=contributions,
        fired_rules=fired_rules,
        top_drivers=_top_drivers(contributions),
        missing_inputs=missing,
        areas=list(features.areas),
        rollout=rollout_for(score, autonomy, policy),
        policy_version=policy.version,
        policy_sha256=policy.sha256,
        context=dict(context or {}),
        findings_summary=findings_summary(features),
        supply_chain={
            "new_components": list(features.new_components),
            "license_violations": [dict(item) for item in features.license_violations],
        },
    )


def effective_values(features: Features, semantic: SemanticVerdict | None) -> dict[str, float]:
    """Normalized values for every weight key; a missing semantic review counts as neutral (0.5)."""
    missing = [key for key in FEATURE_KEYS if key not in features.values]
    if missing:
        raise ValueError(f"features are missing normalized values for: {', '.join(missing)}")
    values = {key: float(features.values[key]) for key in FEATURE_KEYS}
    values[SEMANTIC_KEY] = semantic.score if semantic else NEUTRAL_SEMANTIC_SCORE
    return values


def _apply_rules(
    band: str,
    hard_score: float,
    features: Features,
    values: Mapping[str, float],
    policy: Policy,
    semantic: SemanticVerdict | None,
) -> tuple[str, list[FiredRule]]:
    level = band
    fired: list[FiredRule] = []
    if semantic is not None:
        gap = round(abs(semantic.score - hard_score), 3)
        if gap >= policy.disagreement_threshold:
            level = escalate(level)
            fired.append(
                FiredRule(
                    name=DISAGREEMENT_RULE,
                    effect="escalate+1",
                    reason=(
                        f"The semantic review ({semantic.score:.2f}) and the hard signals ({hard_score:.2f}) "
                        f"disagree by {gap:.2f} (threshold {policy.disagreement_threshold:.2f}); "
                        "autonomy goes up one level."
                    ),
                )
            )
    exact_levels: list[str] = []
    for rule in policy.hard_rules:
        if not rule_fires(rule, features, values, semantic_missing=semantic is None):
            continue
        fired.append(FiredRule(name=rule.name, effect=rule.effect, reason=rule.reason))
        if rule.autonomy is not None:
            exact_levels.append(rule.autonomy)
        elif rule.min_autonomy is not None:
            level = max_level(level, rule.min_autonomy)
    if exact_levels:
        level = max_level(*exact_levels)
    return level, fired


def rule_fires(
    rule: HardRule, features: Features, values: Mapping[str, float], *, semantic_missing: bool
) -> bool:
    """True if every condition in ``rule.when`` holds."""
    return all(
        _condition_holds(key, expected, features, values, semantic_missing)
        for key, expected in rule.when.items()
    )


def _condition_holds(
    key: str, expected: Any, features: Features, values: Mapping[str, float], semantic_missing: bool
) -> bool:
    match key:
        case "secrets_found":
            return features.secrets_found == expected
        case "license_violation":
            return bool(features.license_violations) == expected
        case "is_verified_revert":
            return features.verified_revert == expected
        case "semantic_missing":
            return semantic_missing == expected
        case "min_severity":
            worst = features.max_severity
            return worst is not None and SEVERITY_RANK.get(worst, 0) >= SEVERITY_RANK[expected]
        case "paths_match":
            return any(matches_any(path, expected) for path in features.changed_files)
        case "only_paths_match":
            files = features.changed_files
            return bool(files) and all(matches_any(path, expected) for path in files)
        case "feature_at_least":
            return values.get(expected["feature"], 0.0) >= expected["value"]
    raise ValueError(f"unsupported rule condition {key!r}")


def _top_drivers(contributions: list[Contribution]) -> list[str]:
    ranked = sorted(contributions, key=lambda item: item.contribution, reverse=True)
    return [item.feature for item in ranked if item.contribution > 0][:TOP_DRIVER_COUNT]


def findings_summary(features: Features) -> dict[str, int]:
    """Counts by severity (secrets counted separately) plus pre-existing findings that were not scored."""
    summary = dict.fromkeys(SUMMARY_SEVERITIES, 0)
    secrets = 0
    for finding in features.findings:
        if finding.get("category") == SECRET_DETECTION:
            secrets += 1
        elif finding.get("severity") in summary:
            summary[finding["severity"]] += 1
    return {**summary, "secrets": secrets, "ignored": features.ignored_findings}
