"""Ledger analytics: runtime trust per code area, dashboard KPIs and score calibration."""

from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from riskgate.areas import area_of
from riskgate.ledger.models import FINISHED_OUTCOMES, OUTCOMES, RECORDED_AUTONOMY, parse_iso

# Beta(1, 9) prior over the per-area failure rate: an area with no history starts at 10%.
PRIOR_FAILURES = 1
PRIOR_SUCCESSES = 9
CALIBRATION_BINS = 5


def posterior_failure_rate(successes: int, failures: int) -> float:
    rate = (PRIOR_FAILURES + failures) / (PRIOR_FAILURES + failures + PRIOR_SUCCESSES + successes)
    return round(rate, 4)


def area_outcomes(records: Iterable[Mapping[str, Any]]) -> dict[str, tuple[int, int]]:
    """Map each area to (successes, failures): decisions touching it that were promoted / rolled back."""
    counts: dict[str, list[int]] = {}
    for record in records:
        outcome = record.get("outcome")
        if outcome not in FINISHED_OUTCOMES:
            continue
        for area in set(record.get("areas") or []):
            tally = counts.setdefault(area, [0, 0])
            tally[0 if outcome == "promoted" else 1] += 1
    return {area: (s, f) for area, (s, f) in counts.items()}


def area_trust(records: Iterable[Mapping[str, Any]], paths: Iterable[str] | None = None) -> dict:
    """Trust for the areas of ``paths``; every area seen in the Ledger when no paths are given."""
    counts = area_outcomes(records)
    wanted = [p.strip() for p in paths or [] if p.strip()]
    areas = sorted({area_of(p) for p in wanted}) if wanted else sorted(counts)
    rows = []
    for area in areas:
        successes, failures = counts.get(area, (0, 0))
        rows.append(
            {
                "area": area,
                "successes": successes,
                "failures": failures,
                "failure_rate": posterior_failure_rate(successes, failures),
            }
        )
    return {"areas": rows, "max_failure_rate": max((r["failure_rate"] for r in rows), default=0.0)}


def compute_stats(records: list[Mapping[str, Any]]) -> dict:
    by_autonomy = Counter(r.get("autonomy") for r in records)
    by_outcome = Counter(r.get("outcome") for r in records)
    finished = by_outcome["promoted"] + by_outcome["rolled_back"]
    hands_off_finished = [
        r for r in records if r.get("autonomy") == "hands-off" and r.get("outcome") in FINISHED_OUTCOMES
    ]
    hands_off_failures = sum(1 for r in hands_off_finished if r.get("outcome") == "rolled_back")
    scores = [float(r["score"]) for r in records if isinstance(r.get("score"), int | float)]
    return {
        "decisions": len(records),
        "by_autonomy": {level: by_autonomy[level] for level in RECORDED_AUTONOMY},
        "by_outcome": {outcome: by_outcome[outcome] for outcome in OUTCOMES},
        "hands_off_share": _ratio(by_autonomy["hands-off"], len(records)),
        "rollouts_finished": finished,
        "rollback_rate": _ratio(by_outcome["rolled_back"], finished),
        "hands_off_failure_rate": _ratio(hands_off_failures, len(hands_off_finished)),
        "median_minutes_to_promotion": _median_minutes_to_promotion(records),
        "mean_score": round(statistics.fmean(scores), 4) if scores else None,
    }


def calibration(records: Iterable[Mapping[str, Any]], bins: int = CALIBRATION_BINS) -> dict:
    """Predicted score vs observed rollback rate over equal-width bins of [0, 1].

    Only finished rollouts (promoted or rolled back) carry an observation.
    """
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for record in records:
        score = record.get("score")
        if record.get("outcome") not in FINISHED_OUTCOMES or not isinstance(score, int | float):
            continue
        score = min(max(float(score), 0.0), 1.0)
        rolled_back = 1 if record.get("outcome") == "rolled_back" else 0
        buckets[min(int(score * bins), bins - 1)].append((score, rolled_back))
    observations = [obs for bucket in buckets for obs in bucket]
    return {
        "bins": [_bin_summary(i, bins, bucket) for i, bucket in enumerate(buckets)],
        "finished": len(observations),
        "brier_score": (
            round(statistics.fmean((s - y) ** 2 for s, y in observations), 4) if observations else None
        ),
    }


def _bin_summary(index: int, bins: int, bucket: list[tuple[float, int]]) -> dict:
    rollbacks = sum(y for _, y in bucket)
    return {
        "lower": round(index / bins, 4),
        "upper": round((index + 1) / bins, 4),
        "count": len(bucket),
        "rollbacks": rollbacks,
        "mean_predicted": round(statistics.fmean(s for s, _ in bucket), 4) if bucket else None,
        "observed_rollback_rate": _ratio(rollbacks, len(bucket)),
    }


def _median_minutes_to_promotion(records: Iterable[Mapping[str, Any]]) -> float | None:
    durations = []
    for record in records:
        if record.get("outcome") != "promoted":
            continue
        start = parse_iso((record.get("context") or {}).get("created_at")) or parse_iso(
            record.get("recorded_at")
        )
        end = parse_iso(_first_promotion_at(record))
        if start and end and end >= start:
            durations.append((end - start).total_seconds() / 60)
    return round(statistics.median(durations), 1) if durations else None


def _first_promotion_at(record: Mapping[str, Any]) -> str | None:
    for event in record.get("outcome_history") or []:
        if event.get("outcome") == "promoted":
            return event.get("at")
    return record.get("outcome_at")


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None
