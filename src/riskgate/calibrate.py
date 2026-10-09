"""Policy calibration from real rollout outcomes.

Only ``thresholds.hands_off_below`` is ever changed, and the change is proposed as an MR that the
``self-modification`` rule forces to ``assisted``: agents cannot loosen their own gate unreviewed.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import yaml

from riskgate.policy import Policy, parse_policy

SETTLED_OUTCOMES = ("promoted", "rolled_back")
LOWER_STEP = 0.05
MAX_HANDS_OFF_BELOW = 0.40
MIN_HANDS_OFF_BELOW = 0.05

_HANDS_OFF_LINE = re.compile(r"^(?P<prefix>[ \t]+hands_off_below:[ \t]*)(?P<value>[0-9.]+)", re.MULTILINE)


@dataclass(frozen=True)
class OutcomeStats:
    settled: int
    hands_off: int
    hands_off_failures: int

    @property
    def failure_rate(self) -> float | None:
        return self.hands_off_failures / self.hands_off if self.hands_off else None


def outcome_stats(decisions: Iterable[Mapping[str, Any]]) -> OutcomeStats:
    """Count settled decisions (promoted or rolled back) and hands-off rollbacks among them."""
    settled = [d for d in decisions if isinstance(d, Mapping) and d.get("outcome") in SETTLED_OUTCOMES]
    hands_off = [d for d in settled if d.get("autonomy") == "hands-off"]
    failures = sum(1 for d in hands_off if d.get("outcome") == "rolled_back")
    return OutcomeStats(settled=len(settled), hands_off=len(hands_off), hands_off_failures=failures)


def propose(decisions: list[dict], policy: Policy) -> tuple[dict | None, str]:
    """Return the proposed policy document (or None for no change) and a Markdown rationale."""
    stats = outcome_stats(decisions)
    current = policy.thresholds.hands_off_below
    target, why = _target(stats, policy)
    if target is None or target == current:
        return None, _rationale(stats, policy, None, why)
    proposed = copy.deepcopy(policy.raw)
    proposed["thresholds"]["hands_off_below"] = target
    parse_policy(proposed, source="proposed policy")
    return proposed, _rationale(stats, policy, target, why)


def _target(stats: OutcomeStats, policy: Policy) -> tuple[float | None, str]:
    rules = policy.calibration
    current = policy.thresholds.hands_off_below
    if stats.settled < rules.min_decisions:
        return None, (
            f"Only {stats.settled} settled decisions so far; calibration needs at least {rules.min_decisions}."
        )
    rate = stats.failure_rate
    if rate is None:
        return None, "No settled hands-off decisions yet, so there is no evidence to move the threshold."
    if rate > rules.max_handsoff_failure_rate:
        target = round(max(current - LOWER_STEP, MIN_HANDS_OFF_BELOW), 4)
        if target >= current:
            return (
                None,
                f"The hands-off failure rate is too high, but the threshold is already at the floor ({current:.2f}).",
            )
        return target, (
            f"The hands-off failure rate ({rate:.0%}) is above the limit ({rules.max_handsoff_failure_rate:.0%}), "
            "so fewer changes should ship without a human."
        )
    if stats.hands_off_failures == 0 and stats.hands_off >= rules.min_decisions:
        ceiling = min(MAX_HANDS_OFF_BELOW, policy.thresholds.assisted_at_or_above - 0.01)
        target = round(min(current + rules.raise_step, ceiling), 4)
        if target <= current:
            return (
                None,
                f"No hands-off rollbacks, but the threshold is already at its ceiling ({ceiling:.2f}).",
            )
        return target, (
            f"{stats.hands_off} settled hands-off decisions without a single rollback, "
            "so a little more autonomy is justified."
        )
    if stats.hands_off_failures == 0:
        return None, (
            f"No hands-off rollbacks, but only {stats.hands_off} settled hands-off decisions; "
            f"raising the threshold needs at least {rules.min_decisions}."
        )
    return None, (
        f"The hands-off failure rate ({rate:.0%}) is within the limit "
        f"({rules.max_handsoff_failure_rate:.0%}); no change."
    )


def _rationale(stats: OutcomeStats, policy: Policy, target: float | None, why: str) -> str:
    current = policy.thresholds.hands_off_below
    rate = "n/a" if stats.failure_rate is None else f"{stats.failure_rate:.0%}"
    if target is None:
        verdict = f"**No change** to `thresholds.hands_off_below` ({current:.2f}). {why}"
    else:
        direction = "Lower" if target < current else "Raise"
        verdict = f"**{direction}** `thresholds.hands_off_below` from {current:.2f} to {target:.2f}. {why}"
    return "\n".join(
        [
            "## RiskGate calibration",
            "",
            "| Evidence from the Autonomy Ledger | Value |",
            "|---|---:|",
            f"| Settled decisions (promoted or rolled back) | {stats.settled} |",
            f"| Hands-off decisions | {stats.hands_off} |",
            f"| Hands-off rollbacks | {stats.hands_off_failures} |",
            f"| Hands-off failure rate (limit {policy.calibration.max_handsoff_failure_rate:.0%}) | {rate} |",
            "",
            verdict,
            "",
            "Only `thresholds.hands_off_below` is ever calibrated. A policy MR edits RiskGate's own guardrails, "
            "so the `self-modification` rule forces it to **assisted**: a human must review and merge it.",
            "",
        ]
    )


def dump_policy(raw: dict) -> str:
    """Dump a policy document as YAML, preserving key order (comments are not preserved)."""
    return yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, default_flow_style=False, width=120)


def update_policy_text(text: str, proposed: dict) -> str:
    """Apply the proposed ``hands_off_below`` to the original policy text, keeping its comments and layout."""
    value = proposed["thresholds"]["hands_off_below"]
    updated, count = _HANDS_OFF_LINE.subn(lambda m: f"{m['prefix']}{_format_threshold(value)}", text, count=1)
    if count != 1:
        raise ValueError("cannot find 'hands_off_below' in the policy text")
    document = yaml.safe_load(updated)
    thresholds = document.get("thresholds") if isinstance(document, dict) else None
    if not isinstance(thresholds, dict) or thresholds.get("hands_off_below") != value:
        raise ValueError("'hands_off_below' is not under 'thresholds' in the policy text")
    return updated


def _format_threshold(value: float) -> str:
    text = f"{value:.4f}".rstrip("0")
    integer, _, decimals = text.partition(".")
    return f"{integer}.{decimals.ljust(2, '0')}"
