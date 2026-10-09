from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from riskgate.calibrate import dump_policy, outcome_stats, propose, update_policy_text
from riskgate.policy import Policy, load_policy, parse_policy

Mutation = Callable[[dict[str, Any]], None]


def _decisions(
    hands_off_ok: int = 0, hands_off_failed: int = 0, other: int = 0, pending: int = 0
) -> list[dict]:
    return (
        [{"autonomy": "hands-off", "outcome": "promoted"}] * hands_off_ok
        + [{"autonomy": "hands-off", "outcome": "rolled_back"}] * hands_off_failed
        + [{"autonomy": "supervised", "outcome": "promoted"}] * other
        + [{"autonomy": "hands-off", "outcome": "pending"}] * pending
    )


def test_outcome_stats_counts_only_settled_decisions() -> None:
    stats = outcome_stats(
        [*_decisions(3, 1, 2, pending=5), {"autonomy": "hands-off", "outcome": "merged"}, "junk"]
    )  # type: ignore[list-item]
    assert (stats.settled, stats.hands_off, stats.hands_off_failures) == (6, 4, 1)
    assert stats.failure_rate == 0.25
    assert outcome_stats([]).failure_rate is None


def test_lowers_threshold_when_hands_off_fails_too_often(policy: Policy) -> None:
    proposed, rationale = propose(_decisions(hands_off_ok=8, hands_off_failed=2, other=2), policy)
    assert proposed is not None
    assert proposed["thresholds"]["hands_off_below"] == 0.25
    assert "**Lower** `thresholds.hands_off_below` from 0.30 to 0.25" in rationale
    assert "20%" in rationale
    assert "self-modification" in rationale
    parse_policy(proposed)  # still a valid policy


def test_raises_threshold_after_enough_clean_hands_off_releases(policy: Policy) -> None:
    proposed, rationale = propose(_decisions(hands_off_ok=10, other=3), policy)
    assert proposed is not None
    assert proposed["thresholds"]["hands_off_below"] == 0.32
    assert "**Raise**" in rationale


def test_only_the_hands_off_threshold_changes(policy: Policy) -> None:
    proposed, _ = propose(_decisions(hands_off_ok=8, hands_off_failed=2), policy)
    assert proposed is not None
    original = dict(policy.raw)
    assert {key for key in proposed if proposed[key] != original[key]} == {"thresholds"}
    assert proposed["thresholds"]["assisted_at_or_above"] == policy.thresholds.assisted_at_or_above
    assert policy.raw["thresholds"]["hands_off_below"] == 0.30  # the input policy is not mutated


@pytest.mark.parametrize(
    ("decisions", "reason"),
    [
        (_decisions(hands_off_ok=5, hands_off_failed=4), "Only 9 settled decisions"),
        (_decisions(hands_off_ok=5, pending=20), "Only 5 settled decisions"),
        (_decisions(other=12), "No settled hands-off decisions"),
        (_decisions(hands_off_ok=9, other=5), "only 9 settled hands-off decisions"),
        (_decisions(hands_off_ok=19, hands_off_failed=1), "within the limit"),
    ],
)
def test_no_change(policy: Policy, decisions: list[dict], reason: str) -> None:
    proposed, rationale = propose(decisions, policy)
    assert proposed is None
    assert "**No change**" in rationale
    assert reason in rationale


def test_raise_is_capped(make_policy: Callable[[Mutation], Policy]) -> None:
    near_cap = make_policy(lambda raw: raw["thresholds"].update(hands_off_below=0.39))
    proposed, _ = propose(_decisions(hands_off_ok=12), near_cap)
    assert proposed is not None and proposed["thresholds"]["hands_off_below"] == 0.40
    at_cap = make_policy(lambda raw: raw["thresholds"].update(hands_off_below=0.40))
    proposed, rationale = propose(_decisions(hands_off_ok=12), at_cap)
    assert proposed is None and "ceiling" in rationale


def test_lower_has_a_floor(make_policy: Callable[[Mutation], Policy]) -> None:
    low = make_policy(lambda raw: raw["thresholds"].update(hands_off_below=0.07))
    proposed, _ = propose(_decisions(hands_off_ok=5, hands_off_failed=5), low)
    assert proposed is not None and proposed["thresholds"]["hands_off_below"] == 0.05
    floor = make_policy(lambda raw: raw["thresholds"].update(hands_off_below=0.05))
    proposed, rationale = propose(_decisions(hands_off_ok=5, hands_off_failed=5), floor)
    assert proposed is None and "floor" in rationale


def test_dump_policy_round_trips_in_order(policy: Policy) -> None:
    text = dump_policy(policy.raw)
    assert yaml.safe_load(text) == policy.raw
    assert [line.split(":")[0] for line in text.splitlines() if line and not line.startswith((" ", "-"))][
        :4
    ] == [
        "version",
        "thresholds",
        "bias",
        "weights",
    ]


def test_update_policy_text_keeps_comments(policy: Policy, repo_root: Path, tmp_path: Path) -> None:
    original = (repo_root / ".riskgate" / "policy.yml").read_text(encoding="utf-8")
    proposed, _ = propose(_decisions(hands_off_ok=8, hands_off_failed=2), policy)
    assert proposed is not None
    updated = update_policy_text(original, proposed)
    assert "  hands_off_below: 0.25\n" in updated
    assert "# log1p(lines added+removed) / log1p(800), clipped to [0,1]" in updated
    assert updated.replace("hands_off_below: 0.25", "hands_off_below: 0.30") == original
    target = tmp_path / "policy.yml"
    target.write_text(updated, encoding="utf-8")
    assert load_policy(target).raw == proposed


def test_update_policy_text_formats_and_validates() -> None:
    text = "version: 1\nthresholds:\n  hands_off_below: 0.30\n"
    assert "hands_off_below: 0.325" in update_policy_text(text, {"thresholds": {"hands_off_below": 0.325}})
    assert "hands_off_below: 0.40" in update_policy_text(text, {"thresholds": {"hands_off_below": 0.4}})
    with pytest.raises(ValueError, match="cannot find"):
        update_policy_text("version: 1\n", {"thresholds": {"hands_off_below": 0.3}})
    with pytest.raises(ValueError, match="not under 'thresholds'"):
        update_policy_text("other:\n  hands_off_below: 0.3\n", {"thresholds": {"hands_off_below": 0.25}})
