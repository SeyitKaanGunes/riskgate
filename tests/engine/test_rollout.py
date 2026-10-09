from __future__ import annotations

import pytest

from riskgate.policy import Policy
from riskgate.rollout import interpolate, rollout_for


@pytest.mark.parametrize(
    ("lo", "hi", "score", "expected"),
    [(50, 5, 0.0, 50), (50, 5, 1.0, 5), (50, 5, 0.5, 27.5), (3, 15, 0.25, 6), (50, 5, -1, 50), (50, 5, 2, 5)],
)
def test_interpolate(lo: float, hi: float, score: float, expected: float) -> None:
    assert interpolate(lo, hi, score) == pytest.approx(expected)


def test_spec_example(policy: Policy) -> None:
    assert rollout_for(0.231, "hands-off", policy) == {
        "canary_percent": 40,
        "bake_minutes": 6,
        "max_error_ratio": 0.0408,
        "max_p95_ms": 1200,
        "min_requests": 30,
        "synthetic_rps": 2.0,
        "promotion": "auto",
    }


@pytest.mark.parametrize(
    ("score", "canary", "bake", "error_ratio"),
    [
        (0.0, 50, 3, 0.05),
        (1.0, 5, 15, 0.01),
        (0.5, 30, 9, 0.03),  # canary 27.5 rounds half up to 30
        (0.125, 45, 5, 0.045),  # bake 4.5 rounds half up to 5; canary 44.375 -> 45
        (0.6, 25, 10, 0.026),  # canary 23 -> 25; bake 10.2 -> 10
        (0.95, 5, 14, 0.012),  # canary 7.25 -> 5 (nearest 5)
        (0.333, 35, 7, 0.0367),  # error ratio rounds to 4 decimals
        (-0.5, 50, 3, 0.05),
        (1.5, 5, 15, 0.01),
    ],
)
def test_interpolation_and_rounding(
    policy: Policy, score: float, canary: int, bake: int, error_ratio: float
) -> None:
    plan = rollout_for(score, "supervised", policy)
    assert plan["canary_percent"] == canary
    assert plan["bake_minutes"] == bake
    assert plan["max_error_ratio"] == error_ratio
    assert isinstance(plan["canary_percent"], int) and isinstance(plan["bake_minutes"], int)


@pytest.mark.parametrize(
    ("autonomy", "promotion"),
    [("hands-off", "auto"), ("supervised", "manual"), ("assisted", "manual_all"), ("blocked", "manual_all")],
)
def test_promotion_by_autonomy(policy: Policy, autonomy: str, promotion: str) -> None:
    assert rollout_for(0.5, autonomy, policy)["promotion"] == promotion


def test_unknown_autonomy_is_rejected(policy: Policy) -> None:
    with pytest.raises(ValueError, match="unknown autonomy level"):
        rollout_for(0.5, "yolo", policy)
