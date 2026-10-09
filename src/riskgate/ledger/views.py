"""View models and Jinja setup for the Ledger's HTML pages.

Chart geometry is computed here so the templates only place pre-computed marks.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape

from riskgate.ledger.models import AUTONOMY_LEVELS, parse_iso

AUTONOMY_LABELS = {
    "hands-off": "Hands-off",
    "supervised": "Supervised",
    "assisted": "Assisted",
    "blocked": "Blocked",
}
AUTONOMY_TONES = {"hands-off": "good", "supervised": "warning", "assisted": "serious", "blocked": "neutral"}
AUTONOMY_MEANING = {
    "hands-off": "ships to production with no human",
    "supervised": "a human promotes to production",
    "assisted": "a human reviews before merge",
}
OUTCOME_LABELS = {
    "pending": "Pending",
    "merged": "Merged",
    "human_review": "Human review",
    "deployed_staging": "On staging",
    "awaiting_promotion": "Awaiting promotion",
    "promoted": "Promoted",
    "rolled_back": "Rolled back",
    "abandoned": "Abandoned",
}
OUTCOME_TONES = {
    "pending": "neutral",
    "merged": "info",
    "human_review": "warning",
    "deployed_staging": "info",
    "awaiting_promotion": "warning",
    "promoted": "good",
    "rolled_back": "critical",
    "abandoned": "neutral",
}
CONTEXT_LINKS = (("mr_url", "MR"), ("issue_url", "Issue"), ("pipeline_url", "Pipeline"))
TRUST_SCALE_MAX = 0.5  # the engine normalizes area_failure_rate by 0.5
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# Calibration chart frame (SVG user units).
CAL_WIDTH, CAL_HEIGHT = 360, 288
CAL_LEFT, CAL_RIGHT, CAL_TOP, CAL_BOTTOM = 48, 16, 14, 44
CAL_TICKS = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def make_environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(Path(__file__).parent / "templates"),
        autoescape=select_autoescape(default=True, default_for_string=True),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(
        pct=fmt_pct,
        score=fmt_score,
        when=fmt_when,
        minutes=fmt_minutes,
        num=fmt_number,
        safe_url=safe_url,
        autonomy_label=lambda v: AUTONOMY_LABELS.get(v, str(v or "unknown")),
        autonomy_tone=lambda v: AUTONOMY_TONES.get(v, "neutral"),
        outcome_label=lambda v: OUTCOME_LABELS.get(v, str(v or "unknown")),
        outcome_tone=lambda v: OUTCOME_TONES.get(v, "neutral"),
        humanize=humanize,
        area_label=lambda v: "(repository root)" if v == "." else str(v),
        short_sha=lambda v: str(v)[:8] if v else "",
    )
    env.globals["AUTONOMY_MEANING"] = AUTONOMY_MEANING
    return env


# ---------- formatting ----------


def fmt_pct(value: float | None, digits: int = 0) -> str:
    return "—" if value is None else f"{value * 100:.{digits}f}%"


def fmt_score(value: Any) -> str:
    return f"{value:.3f}" if isinstance(value, int | float) and not isinstance(value, bool) else "—"


def fmt_number(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    if isinstance(value, list | tuple):
        return f"{len(value)} items"
    return str(value)


def fmt_when(value: Any) -> str:
    ts = parse_iso(value) if not isinstance(value, datetime) else value
    if ts is None:
        return "—"
    return f"{ts:%b} {ts.day}, {ts:%H:%M} UTC"


def fmt_minutes(value: float | None) -> str:
    if value is None:
        return "—"
    if value < 90:
        return f"{value:.0f} min"
    return f"{value / 60:.1f} h"


def humanize(name: Any) -> str:
    text = str(name or "").replace("_", " ").replace("-", " ").strip()
    return text[:1].upper() + text[1:]


def safe_url(value: Any) -> str | None:
    """Only absolute http(s) URLs may become links; anything else (javascript:, data:) is dropped."""
    if not isinstance(value, str):
        return None
    parts = urlsplit(value.strip())
    return value.strip() if parts.scheme in ("http", "https") and parts.netloc else None


# ---------- dashboard ----------


def autonomy_rows(stats: Mapping[str, Any]) -> list[dict]:
    counts = stats.get("by_autonomy", {})
    total = stats.get("decisions", 0) or 0
    levels = [*AUTONOMY_LEVELS, *(["blocked"] if counts.get("blocked") else [])]
    peak = max((counts.get(level, 0) for level in levels), default=0)
    return [
        {
            "level": level,
            "count": counts.get(level, 0),
            "share": counts.get(level, 0) / total if total else None,
            "width": round(100 * counts.get(level, 0) / peak, 2) if peak else 0.0,
        }
        for level in levels
    ]


def outcome_rows(stats: Mapping[str, Any]) -> list[dict]:
    """Outcomes grouped by what they mean for the release: shipped, reverted, waiting on a human, in flight."""
    counts = stats.get("by_outcome", {})
    groups = [
        ("Promoted", "good", ("promoted",)),
        ("Rolled back", "critical", ("rolled_back",)),
        ("Waiting on a human", "warning", ("human_review", "awaiting_promotion")),
        ("In flight", "info", ("pending", "merged", "deployed_staging")),
        ("Abandoned", "neutral", ("abandoned",)),
    ]
    rows = [
        {"label": label, "tone": tone, "count": sum(counts.get(o, 0) for o in outcomes)}
        for label, tone, outcomes in groups
    ]
    rows = [r for r in rows if r["count"] or r["label"] != "Abandoned"]
    total = stats.get("decisions", 0) or 0
    peak = max((r["count"] for r in rows), default=0)
    for row in rows:
        row["share"] = row["count"] / total if total else None
        row["width"] = round(100 * row["count"] / peak, 2) if peak else 0.0
    return rows


def trust_rows(trust: Mapping[str, Any]) -> list[dict]:
    rows = []
    for area in trust.get("areas", []):
        rate = float(area["failure_rate"])
        observed = area["successes"] + area["failures"]
        rows.append(
            {
                **area,
                "observed": observed,
                "tone": _trust_tone(rate, observed),
                "label": _trust_label(rate, observed),
                "width": round(100 * min(rate / TRUST_SCALE_MAX, 1.0), 2),
            }
        )
    return sorted(rows, key=lambda r: (-r["failure_rate"], -r["observed"], r["area"]))


def _trust_tone(rate: float, observed: int) -> str:
    if observed == 0:
        return "neutral"
    if rate <= 0.12:
        return "good"
    return "warning" if rate <= 0.25 else "critical"


def _trust_label(rate: float, observed: int) -> str:
    if observed == 0:
        return "No history"
    if rate <= 0.12:
        return "Trusted"
    return "Watch" if rate <= 0.25 else "Low trust"


def calibration_chart(calibration: Mapping[str, Any]) -> dict:
    plot_w = CAL_WIDTH - CAL_LEFT - CAL_RIGHT
    plot_h = CAL_HEIGHT - CAL_TOP - CAL_BOTTOM

    def x(v: float) -> float:
        return round(CAL_LEFT + v * plot_w, 2)

    def y(v: float) -> float:
        return round(CAL_TOP + (1 - v) * plot_h, 2)

    points = [
        {
            **b,
            "cx": x(b["mean_predicted"]),
            "cy": y(b["observed_rollback_rate"]),
            "r": round(4 + min(6.0, 2 * math.sqrt(b["count"])), 2),
        }
        for b in calibration.get("bins", [])
        if b.get("count") and b.get("mean_predicted") is not None
    ]
    for point in points:  # count labels sit above the mark, clear of the curve
        point["label_y"] = round(point["cy"] - point["r"] - 5, 2)
    # Label the diagonal in the upper-left half, where only under-predicted bins would land.
    slope = math.atan2(plot_h, plot_w)
    label_x = x(0.3) - 6 * math.sin(slope)
    label_y = y(0.3) - 6 * math.cos(slope)
    return {
        "width": CAL_WIDTH,
        "height": CAL_HEIGHT,
        "left": CAL_LEFT,
        "right": CAL_WIDTH - CAL_RIGHT,
        "top": CAL_TOP,
        "bottom": CAL_HEIGHT - CAL_BOTTOM,
        "x_ticks": [{"pos": x(t), "label": f"{t:.1f}"} for t in CAL_TICKS],
        "y_ticks": [{"pos": y(t), "label": f"{t * 100:.0f}%"} for t in CAL_TICKS],
        "diagonal": {"x1": x(0), "y1": y(0), "x2": x(1), "y2": y(1)},
        "diagonal_label": {
            "x": round(label_x, 2),
            "y": round(label_y, 2),
            "angle": round(-math.degrees(slope), 2),
        },
        "points": points,
    }


def recent_rows(records: list[Mapping[str, Any]], limit: int = 25) -> list[dict]:
    rows = []
    for record in records[:limit]:
        context = record.get("context") or {}
        rows.append(
            {
                "mr_iid": record.get("mr_iid"),
                "title": context.get("mr_title"),
                "score": record.get("score"),
                "autonomy": record.get("autonomy"),
                "outcome": record.get("outcome"),
                "areas": record.get("areas") or [],
                "drivers": (record.get("top_drivers") or [])[:2],
                "when": context.get("created_at") or record.get("recorded_at"),
                "links": record_links(record),
            }
        )
    return rows


# ---------- decision detail ----------


def record_links(record: Mapping[str, Any]) -> list[dict]:
    context = record.get("context") or {}
    candidates = [(label, context.get(key)) for key, label in CONTEXT_LINKS]
    candidates += [(humanize(name), url) for name, url in (record.get("links") or {}).items()]
    links, seen = [], set()
    for label, url in candidates:
        href = safe_url(url)
        if href and href not in seen:
            seen.add(href)
            links.append({"label": label, "href": href})
    return links


def contribution_rows(record: Mapping[str, Any]) -> list[dict]:
    items = [c for c in record.get("contributions") or [] if isinstance(c, Mapping)]
    items.sort(key=lambda c: float(c.get("contribution") or 0.0), reverse=True)
    peak = max((float(c.get("contribution") or 0.0) for c in items), default=0.0)
    drivers = set(record.get("top_drivers") or [])
    return [
        {
            "feature": c.get("feature"),
            "raw": c.get("raw"),
            "value": c.get("value"),
            "weight": c.get("weight"),
            "contribution": float(c.get("contribution") or 0.0),
            "width": round(100 * max(float(c.get("contribution") or 0.0), 0.0) / peak, 2)
            if peak > 0
            else 0.0,
            "driver": c.get("feature") in drivers,
        }
        for c in items
    ]


def timeline(record: Mapping[str, Any]) -> list[dict]:
    """Decision re-scores and outcome changes in time order."""
    context = record.get("context") or {}
    events = [
        {
            "at": entry.get("created_at"),
            "kind": "decision",
            "title": f"Scored {fmt_score(entry.get('score'))} → {AUTONOMY_LABELS.get(entry.get('autonomy'), '?')}",
            "detail": f"commit {str(entry['sha'])[:8]}" if entry.get("sha") else "",
            "tone": AUTONOMY_TONES.get(entry.get("autonomy"), "neutral"),
            "superseded": True,
        }
        for entry in record.get("history") or []
    ]
    events.append(
        {
            "at": context.get("created_at") or record.get("recorded_at"),
            "kind": "decision",
            "title": f"Scored {fmt_score(record.get('score'))} → "
            f"{AUTONOMY_LABELS.get(record.get('autonomy'), '?')}",
            "detail": f"commit {str(context['sha'])[:8]}" if context.get("sha") else "",
            "tone": AUTONOMY_TONES.get(record.get("autonomy"), "neutral"),
            "superseded": False,
        }
    )
    events += [
        {
            "at": entry.get("at"),
            "kind": "outcome",
            "title": OUTCOME_LABELS.get(entry.get("outcome"), str(entry.get("outcome"))),
            "detail": entry.get("detail") or "",
            "tone": OUTCOME_TONES.get(entry.get("outcome"), "neutral"),
            "superseded": False,
        }
        for entry in record.get("outcome_history") or []
    ]
    return sorted(events, key=_event_order)


def _event_order(event: Mapping[str, Any]) -> tuple[bool, datetime]:
    ts = parse_iso(event["at"])
    return (ts is None, ts or _EPOCH)
