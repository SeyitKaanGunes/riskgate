"""Outputs of a decision: the MR report note, the CI dotenv and the issue summary note."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from riskgate.scoring import Decision
from riskgate.semantic import fenced_json

REPORT_MARKER = "<!-- riskgate:report v1 -->"
SUMMARY_MARKER = "<!-- riskgate:summary v1 -->"
MAX_NOTE_BYTES = 20_000
MAX_LISTED = 10

NEXT_STEPS = {
    "hands-off": (
        "No human needed: the MR auto-merges when the pipeline passes, and the production canary "
        "promotes itself if it stays healthy."
    ),
    "supervised": (
        "The MR auto-merges when the pipeline passes; a human approves the production promotion "
        "after the canary."
    ),
    "assisted": "A human must review and merge this MR, and every production rollout step is manual.",
    "blocked": "Blocked: a human rejected the plan, so nothing ships until the issue is updated.",
}

STAGES: tuple[tuple[str, str, str], ...] = (
    ("plan", "Plan", "Planner agent posted the implementation plan on the issue"),
    ("create", "Create", "Developer agent opened the merge request"),
    ("verify", "Verify", "CI tests plus the agent's semantic risk review"),
    ("package", "Package", "Container image, CycloneDX SBOM and cosign signature"),
    ("secure", "Secure", "Security scanners and supply-chain signals fed the risk gate"),
    ("release", "Release", "Risk-proportional canary rollout and release"),
    ("configure", "Configure", "Policy and infrastructure as code"),
    ("monitor", "Monitor", "Canary analysis against Cloud Monitoring; incident flow on failure"),
    ("govern", "Govern", "Decision and outcome recorded in the Autonomy Ledger"),
)

OUTCOMES = {
    "promoted": "Promoted to production.",
    "rolled_back": "Rolled back: the canary breached its error budget, and an incident was opened.",
    "awaiting_promotion": "The canary is healthy; a human promotes it to production.",
    "awaiting_review": "Waiting for a human to review and merge the merge request.",
    "deployed_staging": "Deployed to staging.",
}

_REPORT_BLOCK = re.compile(r"```[ \t]*json[ \t]+riskgate[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.DOTALL)


# --------------------------------------------------------------------------- MR report note


def to_markdown(decision: Decision) -> str:
    """The MR note: marker, headline, what happens next, the explanation and the decision JSON."""
    head = [
        REPORT_MARKER,
        f"### RiskGate · score {decision.score:.3f} → **{decision.autonomy.upper()}**",
        "",
        NEXT_STEPS.get(decision.autonomy, f"Autonomy level: {decision.autonomy}."),
        "",
        _rollout_line(decision.rollout),
        "",
        _scores_line(decision),
        "",
        *_contributions_table(decision),
        "",
        *_rules_section(decision),
        "",
        _findings_line(decision.findings_summary),
        "",
        _supply_chain_line(decision.supply_chain),
        "",
        _missing_line(decision.missing_inputs),
        "",
    ]
    note = _with_json(head, fenced_json(decision.to_dict()))
    if len(note.encode("utf-8")) > MAX_NOTE_BYTES:
        compact = json.dumps(decision.to_dict(), separators=(",", ":"), ensure_ascii=False).replace(
            "`", "\\u0060"
        )
        note = _with_json(head, compact)
    return note


def _with_json(head: list[str], payload: str) -> str:
    return "\n".join(
        [
            *head,
            "<details><summary>Decision JSON</summary>",
            "",
            "```json riskgate",
            payload,
            "```",
            "",
            "</details>",
            "",
        ]
    )


def _rollout_line(rollout: Mapping[str, Any]) -> str:
    ratio = rollout.get("max_error_ratio")
    budget = f"{float(ratio) * 100:.2f}% errors" if isinstance(ratio, int | float) else "n/a"
    return (
        f"**Rollout plan:** canary {rollout.get('canary_percent', 'n/a')}% · "
        f"bake {rollout.get('bake_minutes', 'n/a')} min · error budget {budget} · "
        f"p95 ≤ {rollout.get('max_p95_ms', 'n/a')} ms · promotion: {rollout.get('promotion', 'n/a')}"
    )


def _scores_line(decision: Decision) -> str:
    semantic = (
        "missing (scored as neutral 0.5)"
        if decision.semantic_score is None
        else f"{decision.semantic_score:.3f}"
    )
    drivers = ", ".join(f"`{name}`" for name in decision.top_drivers) or "none"
    return (
        f"Hard signals {decision.hard_score:.3f} · semantic review {semantic} · "
        f"score band **{decision.band_autonomy}** · top drivers: {drivers} · "
        f"policy v{decision.policy_version} (`{decision.policy_sha256[:12]}`)"
    )


def _contributions_table(decision: Decision) -> list[str]:
    rows = sorted(decision.contributions, key=lambda item: item.contribution, reverse=True)
    return [
        "| Signal | Raw | Normalized | Weight | Contribution |",
        "|---|---:|---:|---:|---:|",
        *(
            f"| `{item.feature}` | {_format_raw(item.raw)} | {item.value:.3f} | {item.weight:g} | {item.contribution:+.3f} |"
            for item in rows
        ),
    ]


def _format_raw(value: object) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:g}"
    return _cell(str(value))


def _rules_section(decision: Decision) -> list[str]:
    if not decision.fired_rules:
        return ["**Fired rules:** none"]
    return [
        "**Fired rules**",
        *(f"- `{rule.name}` ({rule.effect}): {_cell(rule.reason)}" for rule in decision.fired_rules),
    ]


def _findings_line(summary: Mapping[str, Any]) -> str:
    counts = " · ".join(
        f"{key} {summary.get(key, 0)}" for key in ("critical", "high", "medium", "low", "secrets")
    )
    line = f"**Findings in this change:** {counts}"
    ignored = summary.get("ignored", 0)
    if ignored:
        line += f" ({ignored} pre-existing findings outside this change were not scored)"
    return line


def _supply_chain_line(supply_chain: Mapping[str, Any]) -> str:
    components = list(supply_chain.get("new_components") or [])
    violations = list(supply_chain.get("license_violations") or [])
    new_part = f"{len(components)} new components" if components else "no new components"
    if components:
        new_part += f" ({_listing(components)})"
    labels = [
        f"{item.get('component', '?')} {item.get('version', '')} ({item.get('license', '?')})".replace(
            "  ", " "
        )
        if isinstance(item, dict)
        else str(item)
        for item in violations
    ]
    violation_part = f"license violations: {_listing(labels)}" if labels else "license violations: none"
    return f"**Supply chain:** {new_part}; {violation_part}"


def _missing_line(missing: Iterable[str]) -> str:
    items = [f"{item} (scored as neutral 0.5)" if item == "semantic" else item for item in missing]
    return f"**Missing inputs:** {', '.join(items) if items else 'none'}"


def _listing(items: list[str]) -> str:
    shown = ", ".join(f"`{_code(item)}`" for item in items[:MAX_LISTED])
    extra = len(items) - MAX_LISTED
    return f"{shown} and {extra} more" if extra > 0 else shown


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _code(text: str) -> str:
    return " ".join(text.split()).replace("`", "'")


# --------------------------------------------------------------------------- machine outputs


def to_dotenv(decision: Decision) -> str:
    """CI dotenv report lines (``KEY=value``, no quotes)."""
    rollout = decision.rollout
    pairs = (
        ("RISKGATE_SCORE", f"{decision.score:.3f}"),
        ("RISKGATE_AUTONOMY", decision.autonomy),
        ("RISKGATE_CANARY_PERCENT", str(int(rollout["canary_percent"]))),
        ("RISKGATE_BAKE_MINUTES", str(int(rollout["bake_minutes"]))),
        ("RISKGATE_MAX_ERROR_RATIO", f"{float(rollout['max_error_ratio']):.4f}".rstrip("0").rstrip(".")),
        ("RISKGATE_PROMOTION", str(rollout["promotion"])),
    )
    return "".join(f"{key}={value}\n" for key, value in pairs)


def parse_report_note(body: str) -> Decision | None:
    """The decision embedded in a report note, or None if there is no valid ``json riskgate`` block."""
    match = _REPORT_BLOCK.search(body or "")
    if match is None:
        return None
    try:
        return Decision.from_dict(json.loads(match.group(1)))
    except ValueError:
        return None


# --------------------------------------------------------------------------- issue summary


def summary_markdown(decision: Decision, outcome: str, links: dict) -> str:
    """The issue summary note.

    ``links`` maps stage keys (``plan`` ... ``govern``) to evidence URLs; other keys (``mr``,
    ``pipeline``, ...) are listed under "More links". Empty values are skipped.
    """
    links = links or {}
    stage_keys = {key for key, _, _ in STAGES}
    rollout = decision.rollout
    lines = [
        SUMMARY_MARKER,
        f"### RiskGate summary · {outcome.replace('_', ' ')}",
        "",
        f"{OUTCOMES.get(outcome, f'Outcome: {outcome}.')} "
        f"Decision: score {decision.score:.3f} → **{decision.autonomy.upper()}** "
        f"(canary {rollout.get('canary_percent', 'n/a')}%, bake {rollout.get('bake_minutes', 'n/a')} min, "
        f"promotion {rollout.get('promotion', 'n/a')}).",
        "",
        "| Stage | What RiskGate did | Evidence |",
        "|---|---|---|",
    ]
    for key, title, action in STAGES:
        url = links.get(key)
        if url:
            lines.append(f"| ✓ {title} | {action} | [evidence]({_url(url)}) |")
        else:
            lines.append(f"| {title} | {action} | – |")
    extra = [(key, url) for key, url in links.items() if key not in stage_keys and url]
    if extra:
        lines += [
            "",
            "**More links:** " + " · ".join(f"[{_cell(str(key))}]({_url(url)})" for key, url in extra),
        ]
    lines.append("")
    return "\n".join(lines)


def _url(url: Any) -> str:
    return str(url).strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29")
