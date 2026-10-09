"""Risk-proportional rollout: canary size, bake time and error budget scale continuously with the score."""

from __future__ import annotations

import math

from riskgate.policy import BLOCKED, CANARY_PERCENT_BOUNDS, Policy

CANARY_STEP = 5
PROMOTION_BY_AUTONOMY = {
    "hands-off": "auto",
    "supervised": "manual",
    "assisted": "manual_all",
    BLOCKED: "manual_all",
}


def interpolate(lo: float, hi: float, score: float) -> float:
    """Linear interpolation from ``lo`` (score 0) to ``hi`` (score 1); the score is clamped to [0, 1]."""
    clamped = min(max(score, 0.0), 1.0)
    return lo + (hi - lo) * clamped


def _round_half_up(value: float, step: float = 1) -> float:
    # Rounding to 9 decimals first absorbs float noise such as 27.499999999999996.
    return math.floor(round(value / step, 9) + 0.5) * step


def rollout_for(score: float, autonomy: str, policy: Policy) -> dict:
    """The rollout plan for a decision. Rounding is half-up so equal inputs never round differently."""
    if autonomy not in PROMOTION_BY_AUTONOMY:
        raise ValueError(f"unknown autonomy level {autonomy!r}")
    plan = policy.rollout
    low, high = CANARY_PERCENT_BOUNDS
    canary = _round_half_up(
        interpolate(plan.canary_percent.low_risk, plan.canary_percent.high_risk, score), CANARY_STEP
    )
    bake = _round_half_up(interpolate(plan.bake_minutes.low_risk, plan.bake_minutes.high_risk, score))
    error_ratio = interpolate(plan.max_error_ratio.low_risk, plan.max_error_ratio.high_risk, score)
    return {
        "canary_percent": int(min(max(canary, low), high)),
        "bake_minutes": int(bake),
        "max_error_ratio": round(error_ratio, 4),
        "max_p95_ms": plan.max_p95_ms,
        "min_requests": plan.min_requests,
        "synthetic_rps": plan.synthetic_rps,
        "promotion": PROMOTION_BY_AUTONOMY[autonomy],
    }
