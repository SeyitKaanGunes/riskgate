from __future__ import annotations

import threading

import httpx
import pytest

from riskgate.ledger.flags import (
    CALIBRATION_PANEL,
    Feature,
    FlagClient,
    Strategy,
    is_feature_enabled,
    parse_features,
)

URL = "https://gitlab.com/api/v4/feature_flags/unleash/42/client/features"


def features_doc(*features: dict) -> dict:
    return {"version": 1, "features": list(features)}


def flag(name: str, enabled: bool = True, *strategies: tuple[str, dict]) -> dict:
    return {
        "name": name,
        "enabled": enabled,
        "strategies": [{"name": n, "parameters": p} for n, p in strategies],
    }


def test_parse_features_skips_malformed_entries():
    parsed = parse_features(features_doc(flag("a", True, ("default", {})), {"enabled": True}, "junk"))

    assert parsed == {"a": Feature("a", True, (Strategy("default", {}),))}


def test_parse_features_requires_a_feature_list():
    with pytest.raises(ValueError):
        parse_features({"flags": []})


@pytest.mark.parametrize(
    ("feature", "context", "expected"),
    [
        (Feature("f", False, (Strategy("default"),)), {}, False),
        (Feature("f", True), {}, True),
        (Feature("f", True, (Strategy("default"),)), {}, True),
        (Feature("f", True, (Strategy("userWithId", {"userIds": "1"}),)), {"userId": "1"}, False),
        (
            Feature("f", True, (Strategy("gradualRolloutUserId", {"percentage": "100"}),)),
            {"userId": "7"},
            True,
        ),
        (
            Feature("f", True, (Strategy("gradualRolloutUserId", {"percentage": "0"}),)),
            {"userId": "7"},
            False,
        ),
        (Feature("f", True, (Strategy("gradualRolloutUserId", {"percentage": "100"}),)), {}, False),
        (
            Feature("f", True, (Strategy("flexibleRollout", {"rollout": "100", "stickiness": "random"}),)),
            {},
            True,
        ),
        (
            Feature("f", True, (Strategy("flexibleRollout", {"rollout": "0", "stickiness": "default"}),)),
            {},
            False,
        ),
        (
            Feature("f", True, (Strategy("flexibleRollout", {"rollout": "100", "stickiness": "userId"}),)),
            {},
            False,
        ),
        (
            Feature("f", True, (Strategy("flexibleRollout", {"rollout": "100", "stickiness": "sessionId"}),)),
            {"sessionId": "s1"},
            True,
        ),
        (Feature("f", True, (Strategy("flexibleRollout", {"rollout": "bogus"}),)), {"userId": "1"}, False),
        (Feature("f", True, (Strategy("userWithId"), Strategy("default"))), {}, True),
    ],
)
def test_strategy_evaluation(feature, context, expected):
    assert is_feature_enabled(feature, context) is expected


def test_percentage_rollout_is_sticky_and_proportional():
    feature = Feature("f", True, (Strategy("gradualRolloutUserId", {"percentage": "30", "groupId": "f"}),))
    first = [is_feature_enabled(feature, {"userId": str(i)}) for i in range(2000)]
    second = [is_feature_enabled(feature, {"userId": str(i)}) for i in range(2000)]

    assert first == second
    assert 0.25 < sum(first) / len(first) < 0.35


def make_client(handler, **kwargs) -> FlagClient:
    return FlagClient(
        "https://gitlab.com/",
        "42",
        "instance-token",
        "production",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def test_refresh_uses_unleash_headers_and_url():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=features_doc(flag(CALIBRATION_PANEL, False)))

    client = make_client(handler)
    assert client.is_enabled(CALIBRATION_PANEL) is True  # unknown before the first fetch
    assert client.refresh() is True

    assert client.loaded
    assert client.is_enabled(CALIBRATION_PANEL) is False
    assert client.is_enabled("unknown-flag") is True
    assert client.is_enabled("unknown-flag", default=False) is False
    assert str(seen[0].url) == URL
    assert seen[0].headers["UNLEASH-INSTANCEID"] == "instance-token"
    assert seen[0].headers["UNLEASH-APPNAME"] == "production"


def test_failed_refresh_keeps_last_snapshot():
    responses = [
        httpx.Response(200, json=features_doc(flag(CALIBRATION_PANEL, False))),
        httpx.Response(503),
        httpx.Response(200, text="not json"),
    ]
    client = make_client(lambda request: responses.pop(0))

    assert client.refresh() is True
    assert client.refresh() is False
    assert client.refresh() is False
    assert client.is_enabled(CALIBRATION_PANEL) is False


def test_poller_thread_refreshes_and_stops():
    fetched = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        fetched.set()
        return httpx.Response(200, json=features_doc(flag(CALIBRATION_PANEL, True, ("default", {}))))

    client = make_client(handler, interval=60)
    client.start()
    try:
        assert fetched.wait(timeout=5)
    finally:
        client.stop()

    assert client.is_enabled(CALIBRATION_PANEL) is True
