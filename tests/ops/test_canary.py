from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from riskgate.ops import canary
from riskgate.ops.canary import LoadStats, Verdict, judge

ROLLOUT = {"max_error_ratio": 0.04, "max_p95_ms": 1200, "min_requests": 30}


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 6))
        self.now += seconds


def client_for(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def load(requests: int, errors: int = 0, p95: float | None = 100.0) -> LoadStats:
    return LoadStats(requests, errors, round(errors / requests, 4) if requests else 0.0, p95, p95)


def metrics(requests: int, errors: int = 0, p95: float | None = 100.0) -> dict:
    return {"requests": requests, "errors_5xx": errors, "error_ratio": 0.0, "p95_ms": p95}


# --------------------------------------------------------------------------- synthetic load


def test_load_is_paced_cycles_paths_and_counts_failures() -> None:
    clock = FakeClock()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        clock.now += 0.05  # 50 ms per request
        if request.url.path == "/api/stats" and len(seen) % 2 == 0:
            return httpx.Response(500)
        return httpx.Response(404 if request.url.path == "/missing" else 200)

    with client_for(handler) as client:
        stats = canary.run_synthetic_load(
            "https://canary---svc.run.app/",
            ["/health", "/api/stats", "/missing"],
            rps=2,
            seconds=3,
            client=client,
            clock=clock,
            sleep=clock.sleep,
        )
    assert seen == ["/health", "/api/stats", "/missing"] * 2
    # one request every 0.5 s: after a 50 ms request the loop waits 0.45 s
    assert clock.sleeps == [0.45] * 5
    assert stats == LoadStats(requests=6, errors=1, error_ratio=0.1667, p50_ms=50.0, p95_ms=50.0)


def test_transport_failures_count_as_errors() -> None:
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with client_for(handler) as client:
        stats = canary.run_synthetic_load(
            "http://localhost:1",
            ["/health"],
            rps=10,
            seconds=0.3,
            client=client,
            clock=clock,
            sleep=clock.sleep,
        )
    assert (stats.requests, stats.errors, stats.error_ratio) == (3, 3, 1.0)


def test_slow_service_lowers_the_rate_instead_of_overlapping_requests() -> None:
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.now += 2.0
        return httpx.Response(200)

    with client_for(handler) as client:
        stats = canary.run_synthetic_load(
            "http://svc", ["/"], rps=4, seconds=1, client=client, clock=clock, sleep=clock.sleep
        )
    assert clock.sleeps == []
    assert stats.requests == 4
    assert stats.p95_ms == 2000.0


def test_load_rejects_nonsense_parameters() -> None:
    with pytest.raises(ValueError, match="must be positive"):
        canary.run_synthetic_load("http://svc", ["/"], rps=0, seconds=10)


def test_load_without_paths_hits_the_root() -> None:
    clock = FakeClock()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200)

    with client_for(handler) as client:
        canary.run_synthetic_load(
            "http://svc/base", [], rps=1, seconds=1, client=client, clock=clock, sleep=clock.sleep
        )
    assert seen == ["http://svc/base/"]


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [
        ([], 95, None),
        ([7.0], 95, 7.0),
        ([1, 2, 3, 4], 50, 2),
        (list(range(1, 101)), 95, 95),
        ([5, 1, 3], 100, 5),
    ],
)
def test_percentile_is_nearest_rank(values: list[float], pct: float, expected: float | None) -> None:
    assert canary.percentile(values, pct) == expected


# --------------------------------------------------------------------------- smoke


def test_smoke_check_retries_until_success() -> None:
    answers = iter([503, 200])
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(answers) if request.url.path == "/health" else 200)

    with client_for(handler) as client:
        results = canary.smoke_check(
            "https://svc", ["/health", "/version"], client=client, attempts=3, delay=1.5, sleep=sleeps.append
        )
    assert results == [
        {"path": "/health", "url": "https://svc/health", "status": 200, "ok": True, "attempts": 2},
        {"path": "/version", "url": "https://svc/version", "status": 200, "ok": True, "attempts": 1},
    ]
    assert sleeps == [1.5]


def test_smoke_check_reports_the_last_failure() -> None:
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/down":
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(404)

    with client_for(handler) as client:
        results = canary.smoke_check(
            "https://svc", ["/missing", "/down"], client=client, attempts=2, delay=0.0, sleep=sleeps.append
        )
    assert [(r["status"], r["ok"], r["attempts"]) for r in results] == [(404, False, 2), (None, False, 2)]
    assert sleeps == [0.0, 0.0]


# --------------------------------------------------------------------------- judge


def test_healthy_when_a_source_has_enough_clean_requests() -> None:
    verdict = judge(load(120), metrics(10), ROLLOUT)
    assert verdict.status == "healthy"
    assert (
        verdict.reasons[0] == "synthetic: 120 requests, error ratio 0.0000 <= 0.0400, p95 100 ms <= 1200 ms"
    )
    assert verdict.reasons[1].startswith("monitoring: 10 requests")


def test_degraded_by_synthetic_error_ratio() -> None:
    verdict = judge(load(100, errors=5), metrics(100), ROLLOUT)
    assert verdict == Verdict(
        "degraded", ["synthetic: error ratio 0.0500 exceeds 0.0400 (5 of 100 requests failed)"]
    )


def test_degraded_by_monitoring_latency_even_if_synthetic_is_clean() -> None:
    verdict = judge(load(100), metrics(200, p95=1500.0), ROLLOUT)
    assert verdict == Verdict("degraded", ["monitoring: p95 latency 1500 ms exceeds 1200 ms"])


def test_monitoring_ratio_is_computed_from_counts_not_the_rounded_field() -> None:
    rounded = {"requests": 10000, "errors_5xx": 401, "error_ratio": 0.04, "p95_ms": 90.0}
    assert judge(None, rounded, ROLLOUT).status == "degraded"


def test_thresholds_are_strict() -> None:
    at_limit = judge(load(100, errors=4, p95=1200.0), None, ROLLOUT)
    assert at_limit.status == "healthy"


def test_degraded_wins_over_too_few_requests() -> None:
    verdict = judge(load(5, errors=2), None, ROLLOUT)
    assert verdict.status == "degraded"


def test_inconclusive_when_every_source_is_below_min_requests() -> None:
    verdict = judge(load(29), metrics(3), ROLLOUT)
    assert verdict == Verdict(
        "inconclusive",
        [
            "synthetic: 29 requests, fewer than the 30 required",
            "monitoring: 3 requests, fewer than the 30 required",
        ],
    )


def test_sources_without_requests_or_latency_cannot_breach() -> None:
    assert judge(load(0, p95=None), metrics(0, p95=None), ROLLOUT).status == "inconclusive"
    assert judge(load(50, p95=None), None, ROLLOUT).status == "healthy"
    assert "p95 n/a" in judge(load(50, p95=None), None, ROLLOUT).reasons[0]


def test_nothing_measured_is_inconclusive() -> None:
    assert judge(None, None, ROLLOUT) == Verdict(
        "inconclusive", ["no synthetic load and no metrics were measured"]
    )


def test_to_dict_shapes() -> None:
    assert load(10).to_dict() == {
        "requests": 10,
        "errors": 0,
        "error_ratio": 0.0,
        "p50_ms": 100.0,
        "p95_ms": 100.0,
    }
    assert Verdict("healthy", ["ok"]).to_dict() == {"status": "healthy", "reasons": ["ok"]}
