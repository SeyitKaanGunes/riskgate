"""Sample decisions for local demos and screenshots (``RISKGATE_SEED_DEMO=1``, in-memory store only).

The samples are internally consistent: contributions use the default policy weights, the score is
``sigmoid(bias + sum)``, and rollout parameters follow the default rollout interpolation. Links point
to ``gitlab.example.com`` so nothing here can be mistaken for a real project.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from riskgate.ledger.models import utc_now
from riskgate.ledger.store import MemoryStore

DEMO_BASE_URL = "https://gitlab.example.com/riskgate-demo/showcase"
_BIAS = -2.4
_WEIGHTS = {
    "diff_size": 1.2,
    "files_changed": 0.6,
    "sensitive_paths": 2.0,
    "dependency_changes": 0.8,
    "new_dependencies": 1.0,
    "vulnerabilities": 3.0,
    "missing_tests": 0.8,
    "tests_weakened": 2.0,
    "coverage_drop": 1.0,
    "fix_attempts": 0.6,
    "area_failure_rate": 1.5,
    "semantic_risk": 2.5,
}
_RULES = {
    "docs-only": ("autonomy=hands-off", "Documentation-only change."),
    "verified-revert": ("autonomy=hands-off", "Verified revert of a change that failed in production."),
    "self-modification": (
        "autonomy=assisted",
        "The change edits RiskGate's own guardrails; agents may not relax their own gate.",
    ),
    "infrastructure": ("min_autonomy=supervised", "Infrastructure changes get a human before production."),
    "tests-weakened": ("min_autonomy=supervised", "Tests were removed or skipped."),
}


@dataclass(frozen=True)
class _Sample:
    mr_iid: int
    title: str
    hours_ago: float
    lines: int
    files: int
    areas: tuple[str, ...]
    semantic: float
    features: dict[str, tuple[object, float]] = field(default_factory=dict)
    rules: tuple[str, ...] = ()
    autonomy: str | None = None  # set when a rule overrides the score band
    outcomes: tuple[tuple[str, int, str], ...] = ()  # (outcome, minutes after the decision, detail)
    rescored_from: float | None = None  # semantic score of an earlier pipeline on the same MR
    new_components: tuple[str, ...] = ()
    medium_findings: int = 0


_SAMPLES = (
    _Sample(
        101,
        "Add calibration endpoint to the Ledger",
        hours_ago=118,
        lines=42,
        files=4,
        areas=("src/riskgate/ledger", "tests/ledger"),
        semantic=0.18,
        features={"area_failure_rate": (0.1, 0.2)},
        outcomes=(("merged", 3, ""), ("promoted", 14, "Canary 45% healthy for 4 min.")),
    ),
    _Sample(
        102,
        "Docs: explain autonomy levels",
        hours_ago=112,
        lines=18,
        files=2,
        areas=("docs", "."),
        semantic=0.05,
        rules=("docs-only",),
        autonomy="hands-off",
        outcomes=(("merged", 2, ""), ("promoted", 9, "Canary 45% healthy.")),
    ),
    _Sample(
        103,
        "Cache GitLab JWKS keys for one hour",
        hours_ago=101,
        lines=37,
        files=3,
        areas=("src/riskgate", "tests"),
        semantic=0.42,
        features={"sensitive_paths": (1, 0.5)},
        rules=("self-modification",),
        autonomy="assisted",
        outcomes=(
            ("human_review", 1, "Edits auth.py: human review before merge."),
            ("merged", 74, "Approved by a maintainer."),
            ("promoted", 95, ""),
        ),
    ),
    _Sample(
        104,
        "Bump httpx to 0.28.1",
        hours_ago=93,
        lines=12,
        files=1,
        areas=(".",),
        semantic=0.2,
        features={"dependency_changes": (1, 1.0), "new_dependencies": (1, 0.2)},
        new_components=("httpx 0.28.1",),
        outcomes=(
            ("merged", 4, ""),
            ("awaiting_promotion", 18, "Staging verified."),
            ("promoted", 41, "Promoted by the release manager."),
        ),
    ),
    _Sample(
        105,
        "Speed up dashboard queries",
        hours_ago=77,
        lines=96,
        files=5,
        areas=("src/riskgate/ledger",),
        semantic=0.35,
        features={"missing_tests": (1, 1.0), "area_failure_rate": (0.1, 0.2)},
        outcomes=(
            ("merged", 5, ""),
            ("awaiting_promotion", 21, "Staging verified."),
            ("rolled_back", 33, "Canary error ratio 0.072 > 0.022 budget; incident #58 opened."),
        ),
    ),
    _Sample(
        106,
        'Revert "Speed up dashboard queries"',
        hours_ago=76,
        lines=96,
        files=5,
        areas=("src/riskgate/ledger",),
        semantic=0.1,
        features={"area_failure_rate": (0.1538, 0.3077)},
        rules=("verified-revert",),
        autonomy="hands-off",
        outcomes=(("merged", 2, "Verified revert of !105."), ("promoted", 7, "")),
    ),
    _Sample(
        107,
        "Terraform: add a Firestore index",
        hours_ago=52,
        lines=24,
        files=2,
        areas=("infra/terraform", "src/riskgate/ledger"),
        semantic=0.3,
        features={"sensitive_paths": (1, 0.5), "area_failure_rate": (0.1538, 0.3077)},
        rules=("infrastructure",),
        outcomes=(("merged", 6, ""), ("awaiting_promotion", 25, "Waiting for a human to promote.")),
    ),
    _Sample(
        108,
        "Raise hands-off threshold to 0.32 (calibration)",
        hours_ago=30,
        lines=2,
        files=1,
        areas=(".riskgate",),
        semantic=0.4,
        features={"sensitive_paths": (1, 1.0)},
        rules=("self-modification",),
        autonomy="assisted",
        outcomes=(("human_review", 1, "Policy change proposed by the calibration job."),),
    ),
    _Sample(
        109,
        "Retry Ledger writes with backoff",
        hours_ago=26,
        lines=30,
        files=3,
        areas=("src/riskgate", "tests/cli"),
        semantic=0.2,
        features={"area_failure_rate": (0.1, 0.2)},
        outcomes=(("merged", 3, ""), ("promoted", 12, "Canary 45% healthy.")),
    ),
    _Sample(
        110,
        "Parallelise canary analysis",
        hours_ago=9,
        lines=150,
        files=7,
        areas=("src/riskgate/ops", "tests/ops"),
        semantic=0.5,
        features={"fix_attempts": (1, 0.3333), "area_failure_rate": (0.1, 0.2)},
        rescored_from=0.62,
        medium_findings=1,
        outcomes=(("merged", 4, ""), ("deployed_staging", 16, "Staging smoke passed.")),
    ),
    _Sample(
        111,
        "Remove flaky retry test",
        hours_ago=7,
        lines=14,
        files=1,
        areas=("tests/ledger",),
        semantic=0.45,
        features={"tests_weakened": (1.0, 1.0)},
        rules=("tests-weakened",),
        outcomes=(
            ("merged", 30, "Approved after review."),
            ("rolled_back", 48, "Canary p95 1830 ms > 1200 ms; incident #61 opened."),
        ),
    ),
    _Sample(
        112,
        "Add SBOM diff to the gate",
        hours_ago=4,
        lines=140,
        files=6,
        areas=("src/riskgate", "tests/engine"),
        semantic=0.42,
        features={"dependency_changes": (1, 1.0), "new_dependencies": (1, 0.2)},
        new_components=("cyclonedx-python-lib 8.4.0",),
        outcomes=(("merged", 5, ""), ("promoted", 52, "Promoted by the release manager.")),
    ),
    _Sample(
        113,
        "Show the release tag on the dashboard",
        hours_ago=0.4,
        lines=26,
        files=2,
        areas=("src/riskgate/ledger",),
        semantic=0.12,
        features={"area_failure_rate": (0.1538, 0.3077)},
    ),
)


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-z))


def _band(score: float) -> str:
    if score < 0.30:
        return "hands-off"
    return "assisted" if score >= 0.70 else "supervised"


def _interpolate(lo: float, hi: float, score: float) -> float:
    return lo + (hi - lo) * min(max(score, 0.0), 1.0)


def _rollout(score: float, autonomy: str) -> dict:
    canary = min(50, max(5, 5 * round(_interpolate(50, 5, score) / 5)))
    return {
        "canary_percent": canary,
        "bake_minutes": round(_interpolate(3, 15, score)),
        "max_error_ratio": round(_interpolate(0.05, 0.01, score), 4),
        "max_p95_ms": 1200,
        "min_requests": 30,
        "synthetic_rps": 2,
        "promotion": {"hands-off": "auto", "supervised": "manual"}.get(autonomy, "manual_all"),
    }


def _decision(sample: _Sample, semantic: float, created: datetime, sha: str) -> dict:
    features: dict[str, tuple[object, float]] = {name: (0, 0.0) for name in _WEIGHTS}
    features["diff_size"] = (sample.lines, round(min(math.log1p(sample.lines) / math.log1p(800), 1.0), 3))
    features["files_changed"] = (sample.files, round(min(sample.files / 25, 1.0), 3))
    features.update(sample.features)
    features["semantic_risk"] = (semantic, semantic)
    contributions = [
        {
            "feature": name,
            "raw": raw,
            "value": value,
            "weight": _WEIGHTS[name],
            "contribution": round(value * _WEIGHTS[name], 3),
        }
        for name, (raw, value) in features.items()
    ]
    hard_sum = sum(c["contribution"] for c in contributions if c["feature"] != "semantic_risk")
    hard = round(_sigmoid(_BIAS + hard_sum), 3)
    score = round(_sigmoid(_BIAS + sum(c["contribution"] for c in contributions)), 3)
    autonomy = sample.autonomy or _band(score)
    drivers = sorted((c for c in contributions if c["contribution"] > 0), key=lambda c: -c["contribution"])
    mr_url = f"{DEMO_BASE_URL}/-/merge_requests/{sample.mr_iid}"
    return {
        "schema": "riskgate.decision/v1",
        "score": score,
        "hard_score": hard,
        "semantic_score": semantic,
        "autonomy": autonomy,
        "band_autonomy": _band(score),
        "contributions": contributions,
        "fired_rules": [
            {"name": name, "effect": _RULES[name][0], "reason": _RULES[name][1]} for name in sample.rules
        ],
        "top_drivers": [c["feature"] for c in drivers[:3]],
        "missing_inputs": [],
        "areas": list(sample.areas),
        "findings_summary": {
            "critical": 0,
            "high": 0,
            "medium": sample.medium_findings,
            "low": 0,
            "secrets": 0,
        },
        "supply_chain": {"new_components": list(sample.new_components), "license_violations": []},
        "rollout": _rollout(score, autonomy),
        "policy": {"version": 1, "sha256": "demo"},
        "context": {
            "project_id": "demo",
            "mr_iid": sample.mr_iid,
            "issue_iid": sample.mr_iid - 60,
            "mr_title": sample.title,
            "sha": sha,
            "pipeline_id": str(41000 + sample.mr_iid * 7),
            "pipeline_url": f"{DEMO_BASE_URL}/-/pipelines/{41000 + sample.mr_iid * 7}",
            "mr_url": mr_url,
            "issue_url": f"{DEMO_BASE_URL}/-/issues/{sample.mr_iid - 60}",
            "created_at": created.isoformat(timespec="seconds").replace("+00:00", "Z"),
        },
    }


class _ScriptedClock:
    """Returns a pinned time while seeding, then real time."""

    def __init__(self) -> None:
        self.pinned: datetime | None = None

    def __call__(self) -> datetime:
        return self.pinned or utc_now()


def demo_store(now: datetime | None = None) -> MemoryStore:
    """A MemoryStore pre-filled with the sample decisions and their outcome trails."""
    now = now or utc_now()
    clock = _ScriptedClock()
    store = MemoryStore(clock=clock)
    for sample in _SAMPLES:
        created = now - timedelta(hours=sample.hours_ago)
        sha = f"{sample.mr_iid:04x}" + "c0ffee5eed" * 4
        if sample.rescored_from is not None:
            earlier = created - timedelta(minutes=40)
            clock.pinned = earlier
            store.put_decision(_decision(sample, sample.rescored_from, earlier, sha[::-1][:40]))
        clock.pinned = created
        store.put_decision(_decision(sample, sample.semantic, created, sha[:40]))
        for outcome, minutes, detail in sample.outcomes:
            clock.pinned = created + timedelta(minutes=minutes)
            store.update_outcome(sample.mr_iid, outcome, detail)
    clock.pinned = None
    return store
