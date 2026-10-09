from __future__ import annotations

import pytest

from riskgate.ledger.analytics import (
    area_outcomes,
    area_trust,
    calibration,
    compute_stats,
    posterior_failure_rate,
)


def rec(score=0.2, outcome="promoted", autonomy="hands-off", areas=("src/app",), **extra):
    return {"score": score, "outcome": outcome, "autonomy": autonomy, "areas": list(areas), **extra}


@pytest.mark.parametrize(
    ("successes", "failures", "expected"),
    [(0, 0, 0.1), (2, 1, round(2 / 13, 4)), (10, 0, round(1 / 20, 4)), (0, 3, round(4 / 13, 4))],
)
def test_posterior_failure_rate_uses_beta_1_9_prior(successes, failures, expected):
    assert posterior_failure_rate(successes, failures) == expected


def test_area_outcomes_count_only_finished_rollouts():
    records = [
        rec(outcome="promoted", areas=["a", "b"]),
        rec(outcome="promoted", areas=["a", "a"]),
        rec(outcome="rolled_back", areas=["a"]),
        rec(outcome="pending", areas=["a"]),
        rec(outcome="human_review", areas=["b"]),
        rec(outcome="rolled_back", areas=[]),
    ]

    assert area_outcomes(records) == {"a": (2, 1), "b": (1, 0)}


def test_area_trust_maps_paths_to_areas():
    records = [
        rec(outcome="promoted", areas=["src/riskgate/ledger"]),
        rec(outcome="promoted", areas=["src/riskgate/ledger"]),
        rec(outcome="rolled_back", areas=["src/riskgate/ledger"]),
    ]

    trust = area_trust(
        records, ["src/riskgate/ledger/app.py", "src/riskgate/ledger/store.py", "README.md", " "]
    )

    assert trust == {
        "areas": [
            {"area": ".", "successes": 0, "failures": 0, "failure_rate": 0.1},
            {"area": "src/riskgate/ledger", "successes": 2, "failures": 1, "failure_rate": 0.1538},
        ],
        "max_failure_rate": 0.1538,
    }


def test_area_trust_without_paths_lists_known_areas():
    trust = area_trust([rec(areas=["x"]), rec(outcome="rolled_back", areas=["y"])])

    assert [a["area"] for a in trust["areas"]] == ["x", "y"]
    assert trust["max_failure_rate"] == round(2 / 11, 4)


def test_area_trust_empty():
    assert area_trust([]) == {"areas": [], "max_failure_rate": 0.0}


def test_calibration_bins():
    records = [
        rec(score=0.0, outcome="promoted"),
        rec(score=0.15, outcome="rolled_back"),
        rec(score=0.2, outcome="promoted"),
        rec(score=0.6, outcome="rolled_back"),
        rec(score=0.7, outcome="promoted"),
        rec(score=1.0, outcome="rolled_back"),
        rec(score=0.9, outcome="pending"),  # not finished: ignored
        rec(score=None, outcome="promoted"),  # no score: ignored
    ]

    result = calibration(records)

    assert [(b["lower"], b["upper"]) for b in result["bins"]] == [
        (0.0, 0.2),
        (0.2, 0.4),
        (0.4, 0.6),
        (0.6, 0.8),
        (0.8, 1.0),
    ]
    assert [b["count"] for b in result["bins"]] == [2, 1, 0, 2, 1]
    assert [b["rollbacks"] for b in result["bins"]] == [1, 0, 0, 1, 1]
    assert result["bins"][0]["mean_predicted"] == 0.075
    assert result["bins"][0]["observed_rollback_rate"] == 0.5
    assert result["bins"][2]["mean_predicted"] is None
    assert result["bins"][2]["observed_rollback_rate"] is None
    assert result["bins"][3]["observed_rollback_rate"] == 0.5
    assert result["finished"] == 6
    expected_brier = (0.0 + 0.85**2 + 0.04 + 0.16 + 0.49 + 0.0) / 6
    assert result["brier_score"] == round(expected_brier, 4)


def test_calibration_empty():
    result = calibration([rec(outcome="pending")])

    assert result["finished"] == 0
    assert result["brier_score"] is None
    assert all(b["count"] == 0 for b in result["bins"])


def test_stats():
    records = [
        rec(autonomy="hands-off", outcome="promoted", score=0.1,
            context={"created_at": "2026-10-10T12:00:00Z"},
            outcome_history=[{"outcome": "merged", "at": "2026-10-10T12:02:00.000Z"},
                             {"outcome": "promoted", "at": "2026-10-10T12:10:00.000Z"}]),
        rec(autonomy="hands-off", outcome="rolled_back", score=0.2),
        rec(autonomy="supervised", outcome="promoted", score=0.5,
            recorded_at="2026-10-10T12:00:00.000Z", outcome_at="2026-10-10T12:30:00.000Z"),
        rec(autonomy="assisted", outcome="human_review", score=0.8),
    ]  # fmt: skip

    stats = compute_stats(records)

    assert stats["decisions"] == 4
    assert stats["by_autonomy"] == {"hands-off": 2, "supervised": 1, "assisted": 1, "blocked": 0}
    assert stats["by_outcome"]["promoted"] == 2
    assert stats["by_outcome"]["pending"] == 0
    assert stats["hands_off_share"] == 0.5
    assert stats["rollouts_finished"] == 3
    assert stats["rollback_rate"] == 0.3333
    assert stats["hands_off_failure_rate"] == 0.5
    assert stats["median_minutes_to_promotion"] == 20.0
    assert stats["mean_score"] == 0.4


def test_stats_empty():
    stats = compute_stats([])

    assert stats["decisions"] == 0
    assert stats["hands_off_share"] is None
    assert stats["rollback_rate"] is None
    assert stats["median_minutes_to_promotion"] is None
    assert stats["mean_score"] is None
