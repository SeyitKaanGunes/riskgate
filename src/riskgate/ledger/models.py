"""Ledger records: a Decision JSON (``riskgate.decision/v1``) plus its outcome trail.

Every store applies the same pure merge rules from this module, so the memory, SQLite and Firestore
backends cannot drift apart.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

DECISION_SCHEMA = "riskgate.decision/v1"
AUTONOMY_LEVELS = ("hands-off", "supervised", "assisted")
RECORDED_AUTONOMY = (*AUTONOMY_LEVELS, "blocked")
OUTCOMES = (
    "pending",
    "merged",
    "human_review",
    "deployed_staging",
    "awaiting_promotion",
    "promoted",
    "rolled_back",
    "abandoned",
)
FINISHED_OUTCOMES = frozenset({"promoted", "rolled_back"})
# Fields owned by the Ledger; a posted decision cannot set them.
SERVER_FIELDS = frozenset(
    {
        "id",
        "mr_iid",
        "history",
        "outcome_history",
        "outcome_detail",
        "outcome_at",
        "recorded_at",
        "updated_at",
    }
)
MAX_HISTORY = 50  # keeps a Firestore document far below its 1 MiB limit
MAX_DETAIL_CHARS = 4000
MAX_LINKS = 20
MAX_RELEASE_CHARS = 128

Clock = Callable[[], datetime]


class RecordError(ValueError):
    """A decision or outcome payload is not acceptable."""


@dataclass(frozen=True)
class OutcomeUpdate:
    outcome: str
    detail: str = ""
    links: dict[str, str] | None = None
    release: str | None = None


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(ts: datetime) -> str:
    """UTC ISO-8601 with millisecond precision; lexicographic order equals time order."""
    return ts.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def record_id(mr_iid: int) -> str:
    return f"mr-{mr_iid}"


def decision_mr_iid(decision: Mapping[str, Any]) -> int:
    context = decision.get("context")
    raw = context.get("mr_iid") if isinstance(context, Mapping) else None
    if raw is None:
        raw = decision.get("mr_iid")
    if isinstance(raw, bool):
        raise RecordError("context.mr_iid must be a positive integer")
    try:
        mr_iid = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise RecordError("context.mr_iid must be a positive integer") from None
    if mr_iid <= 0:
        raise RecordError("context.mr_iid must be a positive integer")
    return mr_iid


def validate_decision(decision: Any) -> int:
    """Check the fields the Ledger relies on and return the MR IID."""
    if not isinstance(decision, Mapping):
        raise RecordError("the decision must be a JSON object")
    schema = decision.get("schema")
    if schema is not None and schema != DECISION_SCHEMA:
        raise RecordError(f"unsupported schema {schema!r}; expected {DECISION_SCHEMA!r}")
    score = decision.get("score")
    if not _is_unit_number(score):
        raise RecordError("score must be a number in [0, 1]")
    if decision.get("autonomy") not in RECORDED_AUTONOMY:
        raise RecordError(f"autonomy must be one of {', '.join(RECORDED_AUTONOMY)}")
    areas = decision.get("areas", [])
    if not isinstance(areas, list) or not all(isinstance(a, str) for a in areas):
        raise RecordError("areas must be a list of strings")
    if "context" in decision and not isinstance(decision["context"], Mapping):
        raise RecordError("context must be a JSON object")
    return decision_mr_iid(decision)


def validate_outcome_update(body: Any) -> OutcomeUpdate:
    """Parse a ``PATCH /api/decisions/{mr_iid}`` body."""
    if not isinstance(body, Mapping):
        raise RecordError("the body must be a JSON object")
    return OutcomeUpdate(
        outcome=_check_outcome(body.get("outcome")),
        detail=_clean_detail(body.get("detail")),
        links=_clean_links(body.get("links")),
        release=_clean_release(body.get("release")),
    )


def summary_of(record: Mapping[str, Any]) -> dict[str, Any]:
    """The compact entry a superseded decision leaves in ``history``."""
    context = record.get("context") or {}
    return {
        "score": record.get("score"),
        "autonomy": record.get("autonomy"),
        "sha": context.get("sha"),
        "created_at": context.get("created_at") or record.get("recorded_at"),
    }


def merge_decision(existing: Mapping[str, Any] | None, decision: Mapping[str, Any], now: datetime) -> dict:
    """Build the record stored for ``decision``.

    Re-posting an MR appends the previous summary to ``history`` and replaces the decision fields. The
    outcome trail (outcome, detail, links, release) is kept, except that a ``pending`` outcome may be
    replaced by an outcome carried in the new decision.
    """
    mr_iid = validate_decision(decision)
    incoming = {k: copy.deepcopy(v) for k, v in decision.items() if k not in SERVER_FIELDS}
    raw_outcome = incoming.pop("outcome", None)
    new_outcome = _check_outcome(raw_outcome) if raw_outcome is not None else None
    links = _clean_links(incoming.pop("links", None)) or {}
    release = _clean_release(incoming.pop("release", None))
    stamp = iso(now)
    base = copy.deepcopy(dict(existing)) if existing else {}
    history = [*base.get("history", []), summary_of(existing)] if existing else []
    record = {
        **incoming,
        "id": record_id(mr_iid),
        "mr_iid": mr_iid,
        "outcome": base.get("outcome", "pending"),
        "outcome_detail": base.get("outcome_detail", ""),
        "outcome_at": base.get("outcome_at"),
        "outcome_history": base.get("outcome_history", []),
        "links": {**base.get("links", {}), **links},
        "release": release or base.get("release"),
        "history": history[-MAX_HISTORY:],
        "recorded_at": stamp,
        "updated_at": stamp,
    }
    if record["outcome"] == "pending" and new_outcome not in (None, "pending"):
        _record_outcome(record, OutcomeUpdate(outcome=new_outcome), stamp)
    return record


def apply_outcome(record: Mapping[str, Any], update: OutcomeUpdate, now: datetime) -> dict:
    """Return a copy of ``record`` with the new outcome applied and logged."""
    updated = copy.deepcopy(dict(record))
    _record_outcome(updated, update, iso(now))
    return updated


def _record_outcome(record: dict, update: OutcomeUpdate, stamp: str) -> None:
    outcome = _check_outcome(update.outcome)
    detail = _clean_detail(update.detail)
    record["outcome"] = outcome
    record["outcome_detail"] = detail
    record["outcome_at"] = stamp
    trail = [*record.get("outcome_history", []), {"outcome": outcome, "detail": detail, "at": stamp}]
    record["outcome_history"] = trail[-MAX_HISTORY:]
    if update.links:
        record["links"] = {**record.get("links", {}), **_clean_links(update.links)}
    if update.release:
        record["release"] = _clean_release(update.release)
    record["updated_at"] = stamp


def _is_unit_number(value: Any) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0.0 <= value <= 1.0
    )


def _check_outcome(value: Any) -> str:
    if value not in OUTCOMES:
        raise RecordError(f"outcome must be one of {', '.join(OUTCOMES)}")
    return str(value)


def _clean_detail(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RecordError("detail must be a string")
    return value[:MAX_DETAIL_CHARS]


def _clean_links(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise RecordError("links must be an object of name -> URL strings")
    links = {str(k): v for k, v in value.items() if v is not None}
    if len(links) > MAX_LINKS:
        raise RecordError(f"at most {MAX_LINKS} links are accepted")
    if not all(isinstance(v, str) for v in links.values()):
        raise RecordError("link values must be strings")
    return links


def _clean_release(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > MAX_RELEASE_CHARS:
        raise RecordError(f"release must be a string of at most {MAX_RELEASE_CHARS} characters")
    return value
