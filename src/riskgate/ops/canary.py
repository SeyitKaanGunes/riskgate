"""Canary analysis: paced synthetic load, smoke checks, and the healthy/degraded/inconclusive verdict."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

import httpx

from riskgate import __version__

log = logging.getLogger(__name__)

USER_AGENT = f"riskgate-canary/{__version__}"
REQUEST_TIMEOUT_SECONDS = 10.0

Status = Literal["healthy", "degraded", "inconclusive"]


@dataclass(frozen=True)
class LoadStats:
    """Outcome of a synthetic load run. Errors are HTTP 5xx responses and transport failures."""

    requests: int
    errors: int
    error_ratio: float
    p50_ms: float | None
    p95_ms: float | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Verdict:
    status: Status
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "reasons": list(self.reasons)}


def join_url(base: str, path: str) -> str:
    return f"{base.rstrip('/')}/{path.lstrip('/')}"


def percentile(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def load_stats(requests: int, errors: int, latencies_ms: Sequence[float]) -> LoadStats:
    p50 = percentile(latencies_ms, 50)
    p95 = percentile(latencies_ms, 95)
    return LoadStats(
        requests=requests,
        errors=errors,
        error_ratio=round(errors / requests, 4) if requests else 0.0,
        p50_ms=round(p50, 1) if p50 is not None else None,
        p95_ms=round(p95, 1) if p95 is not None else None,
    )


def _default_client() -> httpx.Client:
    return httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT})


def _probe(client: httpx.Client, url: str) -> int | None:
    """GET ``url``; the status code, or None when the request failed before a response."""
    try:
        return client.get(url).status_code
    except httpx.HTTPError as exc:
        log.debug("request to %s failed: %s", url, exc)
        return None


def run_synthetic_load(
    url: str,
    paths: Sequence[str],
    rps: float,
    seconds: float,
    client: httpx.Client | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> LoadStats:
    """Send ``rps`` GET requests per second for ``seconds``, cycling through ``paths``.

    Requests are paced on a fixed schedule (one every ``1/rps`` seconds) and run one at a time, so a slow
    service lowers the achieved rate instead of piling up concurrent requests.
    """
    if rps <= 0 or seconds <= 0:
        raise ValueError(f"rps and seconds must be positive, got rps={rps}, seconds={seconds}")
    targets = [join_url(url, path) for path in paths if path] or [join_url(url, "/")]
    total = max(1, round(rps * seconds))
    interval = 1.0 / rps
    http = client or _default_client()
    errors = 0
    latencies: list[float] = []
    try:
        start = clock()
        for index in range(total):
            delay = start + index * interval - clock()
            if delay > 0:
                sleep(delay)
            began = clock()
            status = _probe(http, targets[index % len(targets)])
            latencies.append((clock() - began) * 1000.0)
            if status is None or status >= 500:
                errors += 1
    finally:
        if client is None:
            http.close()
    stats = load_stats(total, errors, latencies)
    log.info(
        "synthetic load on %s: %d requests, %d errors, p95 %s ms",
        url,
        stats.requests,
        stats.errors,
        stats.p95_ms,
    )
    return stats


def smoke_check(
    url: str,
    paths: Sequence[str],
    *,
    client: httpx.Client | None = None,
    attempts: int = 3,
    delay: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]]:
    """GET each path until it answers 2xx, up to ``attempts`` times. One result dict per path."""
    http = client or _default_client()
    results: list[dict[str, Any]] = []
    try:
        for path in paths:
            target = join_url(url, path)
            status: int | None = None
            tries = 0
            for tries in range(1, max(attempts, 1) + 1):
                status = _probe(http, target)
                if status is not None and 200 <= status < 300:
                    break
                if tries < attempts:
                    sleep(delay)
            ok = status is not None and 200 <= status < 300
            results.append({"path": path, "url": target, "status": status, "ok": ok, "attempts": tries})
    finally:
        if client is None:
            http.close()
    return results


@dataclass(frozen=True)
class _Source:
    name: str
    requests: int
    errors: int
    p95_ms: float | None

    @property
    def error_ratio(self) -> float:
        return self.errors / self.requests if self.requests else 0.0


def _sources(load: LoadStats | None, metrics: Mapping[str, Any] | None) -> list[_Source]:
    sources = []
    if load is not None:
        sources.append(_Source("synthetic", load.requests, load.errors, load.p95_ms))
    if metrics is not None:
        sources.append(
            _Source(
                "monitoring",
                int(metrics.get("requests") or 0),
                int(metrics.get("errors_5xx") or 0),
                metrics.get("p95_ms"),
            )
        )
    return sources


def _p95_text(p95_ms: float | None) -> str:
    return "n/a" if p95_ms is None else f"{p95_ms:.0f} ms"


def judge(load: LoadStats | None, metrics: Mapping[str, Any] | None, rollout: Mapping[str, Any]) -> Verdict:
    """Judge a canary from synthetic load and Cloud Monitoring metrics against the rollout's SLO.

    - degraded: either source exceeds ``max_error_ratio`` or ``max_p95_ms`` (strictly greater);
    - inconclusive: otherwise, when every source has fewer than ``min_requests`` requests;
    - healthy: otherwise.

    A source with no requests cannot breach a threshold. ``load`` or ``metrics`` may be None (not measured).
    """
    max_error_ratio = float(rollout["max_error_ratio"])
    max_p95_ms = float(rollout["max_p95_ms"])
    min_requests = int(rollout["min_requests"])
    sources = _sources(load, metrics)
    breaches: list[str] = []
    for source in sources:
        if source.requests == 0:
            continue
        if source.error_ratio > max_error_ratio:
            breaches.append(
                f"{source.name}: error ratio {source.error_ratio:.4f} exceeds {max_error_ratio:.4f} "
                f"({source.errors} of {source.requests} requests failed)"
            )
        if source.p95_ms is not None and source.p95_ms > max_p95_ms:
            breaches.append(f"{source.name}: p95 latency {source.p95_ms:.0f} ms exceeds {max_p95_ms:.0f} ms")
    if breaches:
        return Verdict("degraded", breaches)
    if not sources:
        return Verdict("inconclusive", ["no synthetic load and no metrics were measured"])
    if all(source.requests < min_requests for source in sources):
        return Verdict(
            "inconclusive",
            [f"{s.name}: {s.requests} requests, fewer than the {min_requests} required" for s in sources],
        )
    return Verdict(
        "healthy",
        [
            f"{s.name}: {s.requests} requests, error ratio {s.error_ratio:.4f} <= {max_error_ratio:.4f}, "
            f"p95 {_p95_text(s.p95_ms)} <= {max_p95_ms:.0f} ms"
            for s in sources
        ],
    )
