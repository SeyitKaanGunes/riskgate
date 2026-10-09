from __future__ import annotations

import copy
from typing import Any

import pytest

from riskgate.ledger.models import (
    MAX_HISTORY,
    OutcomeUpdate,
    RecordError,
    apply_outcome,
    merge_decision,
    validate_outcome_update,
)
from riskgate.ledger.store import FirestoreStore, MemoryStore, SQLiteStore, Store, make_store

# ---------- record rules ----------


def test_new_record_shape(make_decision, clock):
    record = merge_decision(None, make_decision(12), clock())

    assert record["id"] == "mr-12"
    assert record["mr_iid"] == 12
    assert record["outcome"] == "pending"
    assert record["outcome_detail"] == ""
    assert record["outcome_at"] is None
    assert record["links"] == {}
    assert record["release"] is None
    assert record["history"] == []
    assert record["recorded_at"] == "2026-10-10T12:00:00.000Z"
    assert record["schema"] == "riskgate.decision/v1"
    assert record["rollout"]["canary_percent"] == 40


def test_repost_appends_history_and_keeps_outcome(make_decision, clock):
    first = merge_decision(None, make_decision(12, score=0.4, autonomy="supervised", sha="aaa"), clock())
    first = apply_outcome(first, OutcomeUpdate("merged", "auto-merge set", {"mr": "https://x"}), clock())

    clock.advance(minutes=5)
    second = merge_decision(
        first, make_decision(12, score=0.2, sha="bbb", created_at="2026-10-10T12:05:00Z"), clock()
    )

    assert second["score"] == 0.2
    assert second["autonomy"] == "hands-off"
    assert second["history"] == [
        {"score": 0.4, "autonomy": "supervised", "sha": "aaa", "created_at": "2026-10-10T12:00:00Z"}
    ]
    assert second["outcome"] == "merged"
    assert second["outcome_detail"] == "auto-merge set"
    assert second["links"] == {"mr": "https://x"}


def test_repost_may_replace_a_pending_outcome(make_decision, clock):
    first = merge_decision(None, make_decision(12), clock())
    second = merge_decision(first, make_decision(12, outcome="human_review"), clock())

    assert second["outcome"] == "human_review"
    assert second["outcome_history"][-1]["outcome"] == "human_review"


def test_repost_cannot_override_a_settled_outcome_or_server_fields(make_decision, clock):
    first = apply_outcome(
        merge_decision(None, make_decision(12), clock()), OutcomeUpdate("promoted"), clock()
    )
    second = merge_decision(
        first, make_decision(12, outcome="pending", history=["forged"], id="mr-999"), clock()
    )

    assert second["outcome"] == "promoted"
    assert second["id"] == "mr-12"
    assert second["history"][0]["score"] == 0.231


def test_history_is_bounded(make_decision, clock):
    record = None
    for i in range(MAX_HISTORY + 5):
        record = merge_decision(record, make_decision(12, sha=f"sha{i}"), clock())

    assert len(record["history"]) == MAX_HISTORY
    assert record["history"][-1]["sha"] == f"sha{MAX_HISTORY + 3}"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"context": {}}, "mr_iid"),
        ({"context": {"mr_iid": "x"}}, "mr_iid"),
        ({"context": {"mr_iid": 0}}, "mr_iid"),
        ({"context": {"mr_iid": True}}, "mr_iid"),
        ({"score": 1.5}, "score"),
        ({"score": "0.3"}, "score"),
        ({"score": float("nan")}, "score"),
        ({"autonomy": "yolo"}, "autonomy"),
        ({"schema": "riskgate.decision/v2"}, "schema"),
        ({"areas": "src"}, "areas"),
        ({"context": "nope"}, "context"),
        ({"outcome": "shipped"}, "outcome"),
        ({"links": {"mr": 5}}, "link"),
    ],
)
def test_invalid_decisions(make_decision, clock, change, message):
    with pytest.raises(RecordError, match=message):
        merge_decision(None, {**make_decision(12), **change}, clock())


def test_top_level_mr_iid_is_accepted(make_decision, clock):
    decision = make_decision(12)
    decision["context"].pop("mr_iid")
    decision["mr_iid"] = "15"

    assert merge_decision(None, decision, clock())["id"] == "mr-15"


def test_apply_outcome_logs_and_merges(make_decision, clock):
    record = merge_decision(None, make_decision(12), clock())
    clock.advance(minutes=3)
    updated = apply_outcome(
        record, OutcomeUpdate("promoted", "canary healthy", {"release": "https://r"}, "v1.2.0"), clock()
    )

    assert updated["outcome"] == "promoted"
    assert updated["outcome_at"] == "2026-10-10T12:03:00.000Z"
    assert updated["outcome_history"] == [
        {"outcome": "promoted", "detail": "canary healthy", "at": "2026-10-10T12:03:00.000Z"}
    ]
    assert updated["links"] == {"release": "https://r"}
    assert updated["release"] == "v1.2.0"
    assert record["outcome"] == "pending"  # the input is not mutated


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"outcome": "done"},
        {"outcome": "promoted", "detail": 5},
        {"outcome": "promoted", "links": "x"},
        {"outcome": "promoted", "release": 1},
        {"outcome": "promoted", "links": {str(i): "u" for i in range(30)}},
    ],
)
def test_invalid_outcome_updates(body):
    with pytest.raises(RecordError):
        validate_outcome_update(body)


def test_outcome_update_parsing():
    update = validate_outcome_update({"outcome": "rolled_back", "detail": "x" * 5000, "links": {"a": None}})

    assert update.outcome == "rolled_back"
    assert len(update.detail) == 4000
    assert update.links == {}
    assert update.release is None


# ---------- stores ----------


class FakeSnapshot:
    def __init__(self, data: dict | None) -> None:
        self._data = copy.deepcopy(data)
        self.exists = data is not None

    def to_dict(self) -> dict | None:
        return copy.deepcopy(self._data)


class FakeDocument:
    def __init__(self, collection: FakeCollection, doc_id: str) -> None:
        self._collection = collection
        self.id = doc_id

    def get(self, transaction: Any = None) -> FakeSnapshot:
        return FakeSnapshot(self._collection.docs.get(self.id))

    def set(self, data: dict) -> None:
        self._collection.docs[self.id] = copy.deepcopy(data)


class FakeQuery:
    def __init__(self, docs: list[dict], field: str = "", descending: bool = False, limit: int | None = None):
        self._docs, self._field, self._descending, self._limit = docs, field, descending, limit

    def order_by(self, field: str, direction: str = "ASCENDING") -> FakeQuery:
        return FakeQuery(self._docs, field, direction == "DESCENDING", self._limit)

    def limit(self, count: int) -> FakeQuery:
        return FakeQuery(self._docs, self._field, self._descending, count)

    def stream(self):
        docs = sorted(self._docs, key=lambda d: d[self._field], reverse=self._descending)
        return [FakeSnapshot(d) for d in docs[: self._limit]]


class FakeCollection:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}

    def document(self, doc_id: str) -> FakeDocument:
        return FakeDocument(self, doc_id)

    def order_by(self, field: str, direction: str = "ASCENDING") -> FakeQuery:
        return FakeQuery(list(self.docs.values())).order_by(field, direction)


class FakeFirestoreClient:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def collection(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


class FakeTransaction:
    def __init__(self) -> None:
        self.writes = 0

    def set(self, ref: FakeDocument, data: dict) -> None:
        self.writes += 1
        ref.set(data)


@pytest.fixture(params=["memory", "sqlite", "firestore"])
def store(request, tmp_path, clock) -> Store:
    if request.param == "memory":
        return MemoryStore(clock=clock)
    if request.param == "sqlite":
        return SQLiteStore(str(tmp_path / "ledger" / "decisions.db"), clock=clock)
    return FirestoreStore(
        collection="decisions_test",
        client=FakeFirestoreClient(),
        run_transaction=lambda body: body(FakeTransaction()),
        clock=clock,
    )


def test_store_round_trip(store, make_decision, clock):
    assert isinstance(store, Store)
    assert store.get_decision(12) is None

    saved = store.put_decision(make_decision(12))
    assert store.get_decision(12) == saved

    clock.advance(minutes=10)
    updated = store.update_outcome(12, "promoted", "healthy", {"pipeline": "https://p"}, "v1.0.0")
    assert updated["outcome"] == "promoted"
    assert updated["release"] == "v1.0.0"
    assert store.get_decision(12) == updated


def test_store_repost_appends_history(store, make_decision, clock):
    store.put_decision(make_decision(12, score=0.5, autonomy="supervised", sha="one"))
    store.update_outcome(12, "merged")
    clock.advance(minutes=1)
    record = store.put_decision(make_decision(12, sha="two"))

    assert [h["sha"] for h in record["history"]] == ["one"]
    assert record["outcome"] == "merged"
    assert store.get_decision(12)["history"] == record["history"]


def test_store_update_unknown_decision(store):
    assert store.update_outcome(404, "promoted") is None


def test_store_rejects_invalid_outcome(store, make_decision):
    store.put_decision(make_decision(12))
    with pytest.raises(RecordError):
        store.update_outcome(12, "exploded")


def test_store_lists_newest_first_with_limit(store, make_decision, clock):
    for iid in (1, 2, 3):
        store.put_decision(make_decision(iid))
        clock.advance(seconds=1)
    store.update_outcome(1, "merged")

    assert [r["mr_iid"] for r in store.list_decisions()] == [1, 3, 2]
    assert [r["mr_iid"] for r in store.list_decisions(limit=2)] == [1, 3]


def test_sqlite_store_persists_across_instances(tmp_path, make_decision, clock):
    path = str(tmp_path / "ledger.db")
    first = SQLiteStore(path, clock=clock)
    first.put_decision(make_decision(12))
    first.close()

    second = SQLiteStore(path, clock=clock)
    assert second.get_decision(12)["mr_iid"] == 12
    assert len(second.list_decisions()) == 1


def test_firestore_store_writes_inside_transaction(make_decision, clock):
    client = FakeFirestoreClient()
    transactions: list[FakeTransaction] = []

    def run(body):
        transactions.append(FakeTransaction())
        return body(transactions[-1])

    store = FirestoreStore(collection="decisions_production", client=client, run_transaction=run, clock=clock)
    store.put_decision(make_decision(12))
    store.update_outcome(12, "promoted")
    store.update_outcome(99, "promoted")

    assert [t.writes for t in transactions] == [1, 1, 0]
    assert list(client.collections["decisions_production"].docs) == ["mr-12"]
    assert store.collection_name == "decisions_production"


def test_make_store(tmp_path):
    assert isinstance(make_store("memory"), MemoryStore)
    sqlite_store = make_store(f"sqlite:///{(tmp_path / 'x.db').as_posix()}")
    assert isinstance(sqlite_store, SQLiteStore)
    assert isinstance(make_store("sqlite:///:memory:"), SQLiteStore)


@pytest.mark.parametrize("spec", ["postgres://db", "sqlite:///", "", "memory2"])
def test_make_store_rejects_unknown_specs(spec):
    with pytest.raises(ValueError):
        make_store(spec)


def test_make_store_firestore_uses_env_collection(monkeypatch):
    created: dict[str, Any] = {}

    def fake_client(project):
        created["project"] = project
        return FakeFirestoreClient()

    monkeypatch.setattr("riskgate.ledger.store._firestore_client", fake_client)
    store = make_store("firestore", env="staging", project="my-proj")

    assert isinstance(store, FirestoreStore)
    assert store.collection_name == "decisions_staging"
    assert created["project"] == "my-proj"
