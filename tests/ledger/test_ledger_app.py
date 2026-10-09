from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from riskgate.auth import Principal
from riskgate.ledger import app as ledger_app
from riskgate.ledger.app import MAX_BODY_BYTES, create_app, get_principal
from riskgate.ledger.flags import CALIBRATION_PANEL, FlagClient
from riskgate.ledger.settings import LedgerSettings
from riskgate.ledger.store import MemoryStore, SQLiteStore

STATIC = "static-ledger-token"
AUTH = {"Authorization": f"Bearer {STATIC}"}


def settings(**overrides: Any) -> LedgerSettings:
    base = {
        "env": "staging",
        "version": "v1.2.3",
        "revision": "riskgate-ledger-00007-abc",
        "allowed_project_ids": frozenset({"123"}),
        "static_tokens": frozenset({STATIC}),
    }
    base.update(overrides)
    return LedgerSettings(**base)


@pytest.fixture
def store(clock) -> MemoryStore:
    return MemoryStore(clock=clock)


@pytest.fixture
def client(store, jwks) -> TestClient:
    return TestClient(create_app(store, settings(), jwks=jwks))


# ---------- probes ----------


def test_health_and_version(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/version").json() == {
        "version": "v1.2.3",
        "env": "staging",
        "revision": "riskgate-ledger-00007-abc",
    }


# ---------- auth ----------


def test_post_requires_a_bearer_token(client, make_decision):
    response = client.post("/api/decisions", json=make_decision())

    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")


@pytest.mark.parametrize("header", ["Bearer wrong", "Basic abc", f"Token {STATIC}"])
def test_post_rejects_bad_credentials(client, make_decision, header):
    assert (
        client.post("/api/decisions", json=make_decision(), headers={"Authorization": header}).status_code
        == 401
    )


def test_post_accepts_gitlab_id_token(client, make_decision, make_token):
    headers = {"Authorization": f"Bearer {make_token(job_source='duo_workflow')}"}

    assert client.post("/api/decisions", json=make_decision(), headers=headers).status_code == 201


@pytest.mark.parametrize("claims", [{"project_id": "999"}, {"aud": "other"}])
def test_post_rejects_foreign_id_tokens(client, make_decision, make_token, claims):
    headers = {"Authorization": f"Bearer {make_token(**claims)}"}

    assert client.post("/api/decisions", json=make_decision(), headers=headers).status_code == 401


def test_principal_without_write_scope_is_forbidden(store, jwks, make_decision):
    app = create_app(store, settings(), jwks=jwks)
    app.dependency_overrides[get_principal] = lambda: Principal(
        kind="static",
        subject="reader",
        project_id=None,
        ref_protected=False,
        job_source=None,
        scopes=frozenset(),
    )
    client = TestClient(app)

    assert client.post("/api/decisions", json=make_decision()).status_code == 403
    assert client.patch("/api/decisions/12", json={"outcome": "promoted"}).status_code == 403


def test_patch_requires_auth(client, make_decision):
    client.post("/api/decisions", json=make_decision(), headers=AUTH)

    assert client.patch("/api/decisions/12", json={"outcome": "promoted"}).status_code == 401


# ---------- decisions ----------


def test_post_and_get_decision(client, make_decision):
    created = client.post("/api/decisions", json=make_decision(12), headers=AUTH)

    assert created.status_code == 201
    assert created.json()["id"] == "mr-12"
    assert created.json()["outcome"] == "pending"
    assert client.get("/api/decisions/12").json() == created.json()
    assert client.get("/api/decisions/13").status_code == 404


def test_post_validation_errors(client, make_decision):
    assert client.post("/api/decisions", content=b"{not json", headers=AUTH).status_code == 400
    bad = client.post("/api/decisions", json={**make_decision(), "score": 7}, headers=AUTH)
    assert bad.status_code == 422
    assert "score" in bad.json()["detail"]
    assert client.post("/api/decisions", json=[1, 2], headers=AUTH).status_code == 422


def test_post_rejects_oversized_body(client):
    body = json.dumps({"padding": "x" * MAX_BODY_BYTES}).encode()

    assert client.post("/api/decisions", content=body, headers=AUTH).status_code == 413


def test_outcome_update_and_history(client, make_decision):
    client.post(
        "/api/decisions", json=make_decision(12, score=0.5, autonomy="supervised", sha="one"), headers=AUTH
    )
    patched = client.patch(
        "/api/decisions/12",
        json={"outcome": "merged", "detail": "auto-merge", "links": {"mr": "https://gitlab.com/x"}},
        headers=AUTH,
    )
    assert patched.status_code == 200
    assert patched.json()["outcome"] == "merged"

    reposted = client.post("/api/decisions", json=make_decision(12, sha="two"), headers=AUTH).json()
    assert [h["sha"] for h in reposted["history"]] == ["one"]
    assert reposted["outcome"] == "merged"
    assert reposted["links"] == {"mr": "https://gitlab.com/x"}

    released = client.patch(
        "/api/decisions/12", json={"outcome": "promoted", "release": "v1.3.0"}, headers=AUTH
    )
    assert released.json()["release"] == "v1.3.0"
    assert [e["outcome"] for e in released.json()["outcome_history"]] == ["merged", "promoted"]


def test_outcome_update_errors(client, make_decision):
    assert client.patch("/api/decisions/12", json={"outcome": "promoted"}, headers=AUTH).status_code == 404
    client.post("/api/decisions", json=make_decision(12), headers=AUTH)
    assert client.patch("/api/decisions/12", json={"outcome": "nope"}, headers=AUTH).status_code == 422
    assert client.patch("/api/decisions/12", content=b"[", headers=AUTH).status_code == 400


def test_list_decisions_newest_first(client, make_decision, clock):
    for iid in (1, 2, 3):
        client.post("/api/decisions", json=make_decision(iid), headers=AUTH)
        clock.advance(seconds=1)

    assert [r["mr_iid"] for r in client.get("/api/decisions").json()] == [3, 2, 1]
    assert [r["mr_iid"] for r in client.get("/api/decisions?limit=1").json()] == [3]
    assert client.get("/api/decisions?limit=0").status_code == 422


# ---------- analytics ----------


def seed(client, make_decision) -> None:
    rows = [
        (1, 0.1, "hands-off", ["src/riskgate/ledger"], "promoted"),
        (2, 0.3, "hands-off", ["src/riskgate/ledger"], "promoted"),
        (3, 0.65, "supervised", ["src/riskgate/ledger", "infra/terraform"], "rolled_back"),
        (4, 0.9, "assisted", ["infra/terraform"], "human_review"),
    ]
    for iid, score, autonomy, areas, outcome in rows:
        client.post(
            "/api/decisions",
            json=make_decision(iid, score=score, autonomy=autonomy, areas=areas),
            headers=AUTH,
        )
        client.patch(f"/api/decisions/{iid}", json={"outcome": outcome}, headers=AUTH)


def test_trust_endpoint(client, make_decision):
    seed(client, make_decision)

    trust = client.get(
        "/api/trust", params={"paths": "src/riskgate/ledger/app.py,infra/terraform/main.tf,docs/x.md"}
    )

    assert trust.json() == {
        "areas": [
            {"area": "docs", "successes": 0, "failures": 0, "failure_rate": 0.1},
            {"area": "infra/terraform", "successes": 0, "failures": 1, "failure_rate": 0.1818},
            {"area": "src/riskgate/ledger", "successes": 2, "failures": 1, "failure_rate": 0.1538},
        ],
        "max_failure_rate": 0.1818,
    }
    assert [a["area"] for a in client.get("/api/trust").json()["areas"]] == [
        "infra/terraform",
        "src/riskgate/ledger",
    ]


def test_stats_and_calibration_endpoints(client, make_decision):
    seed(client, make_decision)

    stats = client.get("/api/stats").json()
    assert stats["decisions"] == 4
    assert stats["hands_off_share"] == 0.5
    assert stats["rollback_rate"] == 0.3333

    bins = client.get("/api/calibration").json()["bins"]
    assert [b["count"] for b in bins] == [1, 1, 0, 1, 0]
    assert bins[3]["observed_rollback_rate"] == 1.0


# ---------- fault injection ----------


def test_fault_injection_hits_api_reads_only(store, jwks, make_decision):
    client = TestClient(create_app(store, settings(fault_rate=1.0), jwks=jwks))

    response = client.get("/api/stats")
    assert response.status_code == 500
    assert response.headers["x-riskgate-fault"] == "injected"
    assert client.get("/health").status_code == 200
    assert client.get("/version").status_code == 200
    assert client.get("/").status_code == 200
    assert client.post("/api/decisions", json=make_decision(), headers=AUTH).status_code == 201


def test_fault_injection_is_deterministic_per_seed_and_request_id(jwks):
    def outcomes(seed: str) -> list[int]:
        client = TestClient(create_app(MemoryStore(), settings(fault_rate=0.3, fault_seed=seed), jwks=jwks))
        return [
            client.get("/api/stats", headers={"X-Request-Id": f"req-{i}"}).status_code for i in range(300)
        ]

    first, again, other = outcomes("demo"), outcomes("demo"), outcomes("other")

    assert first == again
    assert first != other
    assert set(first) == {200, 500}
    assert 0.2 < first.count(500) / len(first) < 0.4


def test_no_fault_injection_by_default(client):
    assert all(client.get("/api/stats").status_code == 200 for _ in range(20))


# ---------- HTML ----------


def test_dashboard_empty_state(client):
    page = client.get("/")

    assert page.status_code == 200
    assert "No decisions recorded yet" in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert "staging" in page.text and "v1.2.3" in page.text


def test_dashboard_with_data(client, make_decision):
    seed(client, make_decision)
    page = client.get("/").text

    assert "Autonomy distribution" in page
    assert "Calibration" in page
    assert "Runtime trust by code area" in page
    assert 'href="/decisions/3"' in page
    assert "Demo data" not in page


def test_html_escapes_user_controlled_text(client, make_decision):
    decision = make_decision(12, areas=["<img src=x onerror=alert(1)>"])
    decision["context"]["mr_title"] = "<script>alert(1)</script>"
    decision["context"]["mr_url"] = "javascript:alert(1)"
    client.post("/api/decisions", json=decision, headers=AUTH)

    for page in (client.get("/").text, client.get("/decisions/12").text):
        assert "<script>alert(1)</script>" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
        assert "<img src=x" not in page
        assert "javascript:alert" not in page


def test_decision_page(client, make_decision):
    client.post("/api/decisions", json=make_decision(12, sha="one"), headers=AUTH)
    client.patch("/api/decisions/12", json={"outcome": "rolled_back", "detail": "canary 5xx"}, headers=AUTH)
    page = client.get("/decisions/12")

    assert page.status_code == 200
    assert "What drove the score" in page.text
    assert "canary 5xx" in page.text
    assert "Rolled back" in page.text
    assert "https://gitlab.com/group/showcase/-/merge_requests/12" in page.text


def test_decision_page_not_found(client):
    page = client.get("/decisions/77")

    assert page.status_code == 404
    assert "No decision for !77" in page.text


def test_calibration_panel_follows_feature_flag(store, jwks, make_decision):
    flags = FlagClient(
        "https://gitlab.com",
        "42",
        "token",
        "staging",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"features": [{"name": CALIBRATION_PANEL, "enabled": False, "strategies": []}]}
            )
        ),
    )
    client = TestClient(create_app(store, settings(), flags=flags, jwks=jwks))
    seed(client, make_decision)

    assert 'id="cal-title"' in client.get("/").text
    flags.refresh()
    assert 'id="cal-title"' not in client.get("/").text


# ---------- configuration ----------


def test_demo_seed_loads_sample_decisions():
    client = TestClient(create_app(settings=settings(seed_demo=True)))

    assert len(client.get("/api/decisions").json()) >= 12
    assert "Demo data" in client.get("/").text


def test_demo_seed_never_touches_a_persistent_store(tmp_path):
    app = create_app(settings=settings(seed_demo=True, store=f"sqlite:///{(tmp_path / 'l.db').as_posix()}"))

    assert isinstance(app.state.store, SQLiteStore)
    assert TestClient(app).get("/api/decisions").json() == []


def test_settings_from_env():
    s = LedgerSettings.from_env(
        {
            "K_SERVICE": "riskgate-ledger",
            "K_REVISION": "riskgate-ledger-00009-xyz",
            "RISKGATE_ENV": "production",
            "RISKGATE_FAULT_RATE": "0.25",
            "RISKGATE_ALLOWED_PROJECT_IDS": "123, 456,",
            "RISKGATE_LEDGER_TOKENS": "a,b",
            "RISKGATE_GITLAB_PROJECT_ID": "123",
            "RISKGATE_UNLEASH_INSTANCE_ID": "inst",
        }
    )

    assert s.store == "firestore"
    assert s.revision == "riskgate-ledger-00009-xyz"
    assert s.fault_rate == 0.25
    assert s.allowed_project_ids == {"123", "456"}
    assert s.static_tokens == {"a", "b"}
    assert s.audience == "riskgate"
    assert s.flags_enabled


def test_settings_defaults_for_local_runs():
    s = LedgerSettings.from_env({})

    assert (s.env, s.store, s.revision, s.fault_rate, s.seed_demo) == ("local", "memory", "local", 0.0, False)
    assert not s.flags_enabled


@pytest.mark.parametrize("value", ["abc", "1.5", "-0.1"])
def test_settings_reject_bad_fault_rate(value):
    with pytest.raises(ValueError, match="RISKGATE_FAULT_RATE"):
        LedgerSettings.from_env({"RISKGATE_FAULT_RATE": value})


def test_main_serves_on_port_from_env(monkeypatch):
    captured: dict[str, Any] = {}
    monkeypatch.setenv("PORT", "9090")
    monkeypatch.setattr(ledger_app.uvicorn, "run", lambda app, **kwargs: captured.update(app=app, **kwargs))
    monkeypatch.setattr(ledger_app, "_configure_logging", lambda: None)

    ledger_app.main()

    assert captured["host"] == "0.0.0.0"  # noqa: S104 - the Cloud Run container contract
    assert captured["port"] == 9090
    assert captured["proxy_headers"] is True
    assert captured["forwarded_allow_ips"] == "*"
    assert captured["app"].title == "RiskGate Autonomy Ledger"


def test_lifespan_starts_and_stops_flag_poller(store, jwks):
    calls: list[str] = []

    class RecordingFlags:
        def start(self) -> None:
            calls.append("start")

        def stop(self) -> None:
            calls.append("stop")

        def is_enabled(self, name: str, context: Any = None, *, default: bool = True) -> bool:
            return default

    with TestClient(create_app(store, settings(), flags=RecordingFlags(), jwks=jwks)) as client:  # type: ignore[arg-type]
        assert client.get("/health").status_code == 200

    assert calls == ["start", "stop"]


def test_recent_records_cache_expires_and_invalidates(make_decision, clock):
    class CountingStore(MemoryStore):
        reads = 0

        def list_decisions(self, limit: int = 200) -> list[dict]:
            CountingStore.reads += 1
            return super().list_decisions(limit)

    store = CountingStore(clock=clock)
    cache = ledger_app.RecentRecords(store, ttl=5.0, clock=clock.monotonic)
    store.put_decision(make_decision(1))

    assert len(cache.get()) == 1
    store.put_decision(make_decision(2))
    assert len(cache.get()) == 1  # still cached
    clock.advance(seconds=5)
    assert len(cache.get()) == 2
    store.put_decision(make_decision(3))
    cache.invalidate()
    assert len(cache.get()) == 3
    assert CountingStore.reads == 3
