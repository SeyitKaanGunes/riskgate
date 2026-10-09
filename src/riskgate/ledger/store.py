"""Decision storage for the Autonomy Ledger: in-memory, SQLite and Firestore backends."""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast, runtime_checkable

from riskgate.ledger.models import (
    Clock,
    OutcomeUpdate,
    apply_outcome,
    merge_decision,
    record_id,
    utc_now,
    validate_decision,
)

T = TypeVar("T")
DEFAULT_LIMIT = 200
MAX_LIMIT = 5000


@runtime_checkable
class Store(Protocol):
    def put_decision(self, rec: dict) -> dict: ...

    def get_decision(self, mr_iid: int) -> dict | None: ...

    def update_outcome(
        self,
        mr_iid: int,
        outcome: str,
        detail: str = "",
        links: dict | None = None,
        release: str | None = None,
    ) -> dict | None: ...

    def list_decisions(self, limit: int = DEFAULT_LIMIT) -> list[dict]: ...


def _clamp_limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _newest_first(records: list[dict]) -> list[dict]:
    return sorted(records, key=lambda r: (r.get("updated_at") or "", r.get("mr_iid") or 0), reverse=True)


class MemoryStore:
    """Process-local store; the default for local runs and tests."""

    def __init__(self, *, clock: Clock = utc_now) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._records: dict[int, dict] = {}

    def put_decision(self, rec: dict) -> dict:
        mr_iid = validate_decision(rec)
        with self._lock:
            record = merge_decision(self._records.get(mr_iid), rec, self._clock())
            self._records[mr_iid] = record
            return copy.deepcopy(record)

    def get_decision(self, mr_iid: int) -> dict | None:
        with self._lock:
            record = self._records.get(mr_iid)
            return copy.deepcopy(record) if record else None

    def update_outcome(
        self,
        mr_iid: int,
        outcome: str,
        detail: str = "",
        links: dict | None = None,
        release: str | None = None,
    ) -> dict | None:
        update = OutcomeUpdate(outcome=outcome, detail=detail, links=links, release=release)
        with self._lock:
            record = self._records.get(mr_iid)
            if record is None:
                return None
            self._records[mr_iid] = apply_outcome(record, update, self._clock())
            return copy.deepcopy(self._records[mr_iid])

    def list_decisions(self, limit: int = DEFAULT_LIMIT) -> list[dict]:
        with self._lock:
            records = copy.deepcopy(list(self._records.values()))
        return _newest_first(records)[: _clamp_limit(limit)]


class SQLiteStore:
    """Single-file store (stdlib sqlite3, one JSON column). Suitable for one instance only."""

    _SCHEMA = (
        "CREATE TABLE IF NOT EXISTS decisions ("
        " mr_iid INTEGER PRIMARY KEY,"
        " updated_at TEXT NOT NULL,"
        " record TEXT NOT NULL)"
    )

    def __init__(self, path: str, *, clock: Clock = utc_now) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        with self._conn:
            self._conn.execute(self._SCHEMA)
            self._conn.execute("CREATE INDEX IF NOT EXISTS decisions_updated ON decisions (updated_at)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def put_decision(self, rec: dict) -> dict:
        mr_iid = validate_decision(rec)
        with self._lock, self._conn:
            record = merge_decision(self._load(mr_iid), rec, self._clock())
            self._save(record)
        return record

    def get_decision(self, mr_iid: int) -> dict | None:
        with self._lock:
            return self._load(mr_iid)

    def update_outcome(
        self,
        mr_iid: int,
        outcome: str,
        detail: str = "",
        links: dict | None = None,
        release: str | None = None,
    ) -> dict | None:
        update = OutcomeUpdate(outcome=outcome, detail=detail, links=links, release=release)
        with self._lock, self._conn:
            record = self._load(mr_iid)
            if record is None:
                return None
            updated = apply_outcome(record, update, self._clock())
            self._save(updated)
        return updated

    def list_decisions(self, limit: int = DEFAULT_LIMIT) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT record FROM decisions ORDER BY updated_at DESC, mr_iid DESC LIMIT ?",
                (_clamp_limit(limit),),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def _load(self, mr_iid: int) -> dict | None:
        row = self._conn.execute("SELECT record FROM decisions WHERE mr_iid = ?", (mr_iid,)).fetchone()
        return json.loads(row[0]) if row else None

    def _save(self, record: dict) -> None:
        self._conn.execute(
            "INSERT INTO decisions (mr_iid, updated_at, record) VALUES (?, ?, ?)"
            " ON CONFLICT(mr_iid) DO UPDATE SET updated_at = excluded.updated_at, record = excluded.record",
            (record["mr_iid"], record["updated_at"], json.dumps(record, separators=(",", ":"))),
        )


TransactionRunner = Callable[[Callable[[Any], T]], T]


class FirestoreStore:
    """Firestore (Native mode) store, shared by every revision and instance of a service.

    ``client`` and ``run_transaction`` are injectable so the store can be tested with fakes; by default
    ``google.cloud.firestore`` is imported lazily and read-modify-write runs in a Firestore transaction.
    """

    def __init__(
        self,
        project: str | None = None,
        collection: str = "decisions_local",
        *,
        client: Any | None = None,
        run_transaction: TransactionRunner | None = None,
        clock: Clock = utc_now,
    ) -> None:
        self._client = client if client is not None else _firestore_client(project)
        self._collection = self._client.collection(collection)
        self._run_transaction = run_transaction or self._firestore_transaction
        self._clock = clock
        self.collection_name = collection

    def put_decision(self, rec: dict) -> dict:
        mr_iid = validate_decision(rec)
        record = self._mutate(mr_iid, lambda current: merge_decision(current, rec, self._clock()))
        return cast(dict, record)  # merge_decision always produces a record

    def get_decision(self, mr_iid: int) -> dict | None:
        snapshot = self._collection.document(record_id(mr_iid)).get()
        return snapshot.to_dict() if snapshot.exists else None

    def update_outcome(
        self,
        mr_iid: int,
        outcome: str,
        detail: str = "",
        links: dict | None = None,
        release: str | None = None,
    ) -> dict | None:
        update = OutcomeUpdate(outcome=outcome, detail=detail, links=links, release=release)
        return self._mutate(
            mr_iid, lambda current: apply_outcome(current, update, self._clock()) if current else None
        )

    def list_decisions(self, limit: int = DEFAULT_LIMIT) -> list[dict]:
        query = self._collection.order_by("updated_at", direction="DESCENDING").limit(_clamp_limit(limit))
        return [snapshot.to_dict() for snapshot in query.stream()]

    def _mutate(self, mr_iid: int, change: Callable[[dict | None], dict | None]) -> dict | None:
        ref = self._collection.document(record_id(mr_iid))

        def body(transaction: Any) -> dict | None:
            snapshot = ref.get(transaction=transaction)
            new = change(snapshot.to_dict() if snapshot.exists else None)
            if new is not None:
                transaction.set(ref, new)
            return new

        return self._run_transaction(body)

    def _firestore_transaction(self, body: Callable[[Any], T]) -> T:
        from google.cloud import firestore

        return firestore.transactional(body)(self._client.transaction())


def _firestore_client(project: str | None) -> Any:
    try:
        from google.cloud import firestore
    except ImportError as exc:  # pragma: no cover - depends on the installed extras
        raise RuntimeError(
            "RISKGATE_STORE=firestore needs google-cloud-firestore (install riskgate[gcp])"
        ) from exc
    return firestore.Client(project=project or None)


def make_store(spec: str, *, env: str = "local", project: str | None = None) -> Store:
    """Build a store from a ``RISKGATE_STORE`` value: ``memory``, ``sqlite:///path.db`` or ``firestore``."""
    spec = spec.strip()
    if spec == "memory":
        return MemoryStore()
    if spec.startswith("sqlite:///"):
        path = spec.removeprefix("sqlite:///")
        if not path:
            raise ValueError("RISKGATE_STORE sqlite:/// needs a file path, e.g. sqlite:///ledger.db")
        return SQLiteStore(path)
    if spec == "firestore":
        return FirestoreStore(project=project, collection=f"decisions_{env}")
    raise ValueError(f"unsupported RISKGATE_STORE {spec!r}; use memory, sqlite:///path.db or firestore")
