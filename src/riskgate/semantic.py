"""The agent's semantic risk review: validation, MR note rendering and parsing."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

SEMANTIC_MARKER = "<!-- riskgate:semantic v1 -->"
LEVELS = ("low", "medium", "high")
CHANGE_TYPES = ("feature", "fix", "refactor", "docs", "chore", "security")
DEFAULT_CHANGE_TYPE = "chore"
MAX_CONCERNS = 20
MAX_TEXT = 2000

_BLOCK = re.compile(r"```[ \t]*json[ \t]+riskgate-semantic[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.DOTALL)


@dataclass
class SemanticVerdict:
    score: float
    level: str
    summary: str
    concerns: list[dict] = field(default_factory=list)
    release_note: str = ""
    change_type: str = DEFAULT_CHANGE_TYPE
    sha: str | None = None
    mr_iid: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def level_for(score: float) -> str:
    if score < 0.3:
        return "low"
    if score < 0.7:
        return "medium"
    return "high"


def validate_verdict(obj: dict) -> SemanticVerdict:
    """Normalize an agent-written verdict. Only a missing or non-numeric ``score`` makes it unusable."""
    if not isinstance(obj, dict):
        raise ValueError(f"semantic verdict must be a JSON object, got {type(obj).__name__}")
    score = _score(obj.get("score"))
    level = obj.get("level")
    return SemanticVerdict(
        score=score,
        level=level if level in LEVELS else level_for(score),
        summary=_text(obj.get("summary")),
        concerns=_concerns(obj.get("concerns")),
        release_note=_text(obj.get("release_note")),
        change_type=obj["change_type"] if obj.get("change_type") in CHANGE_TYPES else DEFAULT_CHANGE_TYPE,
        sha=obj["sha"] if isinstance(obj.get("sha"), str) and obj["sha"].strip() else None,
        mr_iid=_optional_int(obj.get("mr_iid")),
    )


def _score(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"semantic verdict needs a numeric 'score', got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"semantic verdict 'score' must be finite, got {value!r}")
    return round(min(max(float(value), 0.0), 1.0), 3)


def _text(value: Any) -> str:
    return value.strip()[:MAX_TEXT] if isinstance(value, str) else ""


def _concerns(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    concerns = []
    for item in value[:MAX_CONCERNS]:
        if not isinstance(item, dict):
            continue
        severity = item.get("severity")
        concerns.append(
            {
                "area": _text(item.get("area")),
                "severity": severity if severity in LEVELS else "medium",
                "detail": _text(item.get("detail")),
            }
        )
    return concerns


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def parse_semantic_note(body: str) -> SemanticVerdict | None:
    """Find the ``json riskgate-semantic`` block in a note body and validate it."""
    match = _BLOCK.search(body or "")
    if match is None:
        return None
    try:
        return validate_verdict(json.loads(match.group(1)))
    except (ValueError, json.JSONDecodeError):
        return None


def render_semantic_note(v: SemanticVerdict) -> str:
    """Marker, a human-readable review and the machine-readable block."""
    lines = [
        SEMANTIC_MARKER,
        f"### RiskGate semantic review · risk {v.score:.2f} ({v.level})",
        "",
        _one_line(v.summary) or "_No summary provided._",
        "",
    ]
    if v.concerns:
        lines.append("**Concerns**")
        lines.extend(
            f"- **{c['severity']}** `{_inline_code(c['area']) or 'general'}`: {_one_line(c['detail'])}"
            for c in v.concerns
        )
        lines.append("")
    lines.append(f"**Change type:** {v.change_type}")
    if v.release_note:
        lines.append(f"**Release note:** {_one_line(v.release_note)}")
    if v.sha:
        lines.append(f"**Reviewed commit:** `{_inline_code(v.sha)}`")
    lines += ["", "```json riskgate-semantic", fenced_json(v.to_dict()), "```", ""]
    return "\n".join(lines)


def fenced_json(data: Any) -> str:
    """Pretty JSON that cannot close a Markdown code fence (backticks are escaped)."""
    return json.dumps(data, indent=2, ensure_ascii=False).replace("`", "\\u0060")


def _one_line(text: str) -> str:
    """Collapse whitespace and defuse code fences so agent text cannot open a fake block."""
    return " ".join(text.split()).replace("```", "'''")


def _inline_code(text: str) -> str:
    return text.replace("`", "'")
