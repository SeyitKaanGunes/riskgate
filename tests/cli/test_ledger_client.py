from __future__ import annotations

import json
from collections.abc import Iterator

import httpx
import pytest
import respx

from riskgate.config import Config, UrlsConfig
from riskgate.ledger_client import LedgerClient

from .helpers import LEDGER


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mock:
        yield mock


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def ledger(sleeps: list[float]) -> Iterator[LedgerClient]:
    with LedgerClient(f"{LEDGER}/", "id-token", sleep=sleeps.append) as client:
        yield client


def test_from_env_prefers_the_env_url_over_config(monkeypatch: pytest.MonkeyPatch) -> None:
    config = Config(urls=UrlsConfig(ledger_production="https://config.example"))
    assert LedgerClient.from_env(config).base_url == "https://config.example"
    monkeypatch.setenv("RISKGATE_LEDGER_URL", LEDGER)
    monkeypatch.setenv("RISKGATE_ID_TOKEN", "jwt")
    client = LedgerClient.from_env(config)
    assert (client.base_url, client.token, client.enabled) == (LEDGER, "jwt", True)


def test_disabled_without_url(router: respx.MockRouter) -> None:
    client = LedgerClient.from_env(None)
    assert not client.enabled
    assert client.get_decision(1) is None
    assert client.list_decisions() == []
    assert client.record_decision({"score": 0.1}) is None
    assert client.decision_url(3) is None
    assert not router.calls


def test_record_decision_posts_with_bearer_token(router: respx.MockRouter, ledger: LedgerClient) -> None:
    route = router.post(f"{LEDGER}/api/decisions").respond(201, json={"id": "mr-7"})
    assert ledger.record_decision({"schema": "riskgate.decision/v1"}) == {"id": "mr-7"}
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer id-token"
    assert json.loads(request.content) == {"schema": "riskgate.decision/v1"}


def test_writes_need_a_token(router: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    client = LedgerClient(LEDGER, None)
    assert client.update_outcome(7, "promoted") is None
    assert not router.calls
    assert "RISKGATE_ID_TOKEN is not set" in caplog.text


def test_update_outcome_body(router: respx.MockRouter, ledger: LedgerClient) -> None:
    route = router.patch(f"{LEDGER}/api/decisions/7").respond(json={"outcome": "promoted"})
    ledger.update_outcome(7, "promoted", "canary healthy", links={"pipeline": "https://x"}, release="v1.2.0")
    assert json.loads(route.calls.last.request.content) == {
        "outcome": "promoted",
        "detail": "canary healthy",
        "links": {"pipeline": "https://x"},
        "release": "v1.2.0",
    }
    ledger.update_outcome(7, "rolled_back")
    assert json.loads(route.calls.last.request.content) == {"outcome": "rolled_back", "detail": ""}


def test_get_decision_and_missing_record(router: respx.MockRouter, ledger: LedgerClient) -> None:
    router.get(f"{LEDGER}/api/decisions/7").respond(json={"outcome": "rolled_back"})
    router.get(f"{LEDGER}/api/decisions/8").respond(404, json={"detail": "no decision"})
    assert ledger.get_decision(7) == {"outcome": "rolled_back"}
    assert ledger.get_decision(8) is None


def test_list_decisions_passes_the_limit(router: respx.MockRouter, ledger: LedgerClient) -> None:
    route = router.get(f"{LEDGER}/api/decisions").respond(json=[{"mr_iid": 1}, "junk"])
    assert ledger.list_decisions(limit=50) == [{"mr_iid": 1}]
    assert route.calls.last.request.url.params["limit"] == "50"


def test_area_trust_sends_one_path_per_area(router: respx.MockRouter, ledger: LedgerClient) -> None:
    route = router.get(f"{LEDGER}/api/trust").respond(json={"areas": [], "max_failure_rate": 0.1})
    ledger.area_trust(["src/app/a.py", "./src/app/b.py", "README.md", "infra/tf/main.tf", ""])
    assert route.calls.last.request.url.params["paths"] == "README.md,infra/tf/main.tf,src/app/a.py"


def test_area_trust_without_paths_makes_no_call(router: respx.MockRouter, ledger: LedgerClient) -> None:
    assert ledger.area_trust([]) == {"areas": [], "max_failure_rate": 0.0}
    assert not router.calls


def test_gets_are_retried_on_5xx(router: respx.MockRouter, ledger: LedgerClient, sleeps: list[float]) -> None:
    route = router.get(f"{LEDGER}/api/trust")
    route.side_effect = [httpx.Response(500), httpx.Response(200, json={"areas": []})]
    assert ledger.area_trust(["a/b.py"]) == {"areas": []}
    assert route.call_count == 2 and sleeps == [0.5]


def test_errors_are_logged_never_raised(
    router: respx.MockRouter, ledger: LedgerClient, sleeps: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    router.get(f"{LEDGER}/api/decisions/7").respond(500, text="boom")
    router.get(f"{LEDGER}/api/decisions").mock(side_effect=httpx.ConnectError("refused"))
    router.post(f"{LEDGER}/api/decisions").respond(401, json={"detail": "bad token"})
    router.patch(f"{LEDGER}/api/decisions/7").mock(side_effect=httpx.ReadTimeout("slow"))
    router.get(f"{LEDGER}/api/trust").respond(200, text="not json")
    assert ledger.get_decision(7) is None
    assert ledger.list_decisions() == []
    assert ledger.record_decision({}) is None
    assert ledger.update_outcome(7, "promoted") is None
    assert ledger.area_trust(["a/b.py"]) is None
    assert sleeps == [0.5, 1.0, 0.5, 1.0]  # only the two GETs that failed retryably were retried
    assert "HTTP 500" in caplog.text and "HTTP 401" in caplog.text and "invalid JSON" in caplog.text


def test_writes_are_not_retried_on_5xx(router: respx.MockRouter, ledger: LedgerClient) -> None:
    route = router.post(f"{LEDGER}/api/decisions").respond(503)
    assert ledger.record_decision({}) is None
    assert route.call_count == 1


def test_invalid_url_is_handled(caplog: pytest.LogCaptureFixture) -> None:
    client = LedgerClient("ledger.example.com", "t", retries=0)
    assert client.get_decision(1) is None
    assert "failed" in caplog.text


def test_decision_url() -> None:
    assert LedgerClient(LEDGER, None).decision_url(12) == f"{LEDGER}/decisions/12"
