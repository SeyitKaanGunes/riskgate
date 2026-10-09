"""Best-effort client for the Autonomy Ledger API.

The Ledger is evidence and feedback, never a dependency of the gate: every method logs a warning on
network or HTTP errors and returns ``None`` (or ``[]``) instead of raising. Reads are retried on 5xx
because the demo Ledger injects faults into ``/api/*`` GETs.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterable
from typing import Any

import httpx

from riskgate import __version__
from riskgate.areas import area_of, normalize_path
from riskgate.config import Config

DEFAULT_LIMIT = 200
READ_RETRIES = 2
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})

log = logging.getLogger(__name__)


class LedgerClient:
    def __init__(
        self,
        base_url: str | None,
        token: str | None,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
        *,
        retries: int = READ_RETRIES,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/") or None
        self.token = token or None
        self._retries = max(retries, 0)
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep or time.sleep
        self._http = httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={"Accept": "application/json", "User-Agent": f"riskgate/{__version__}"},
        )

    @classmethod
    def from_env(cls, config: Config | None = None) -> LedgerClient:
        """URL from ``RISKGATE_LEDGER_URL`` (else ``urls.ledger_production``); token ``RISKGATE_ID_TOKEN``."""
        url = os.environ.get("RISKGATE_LEDGER_URL", "").strip()
        if not url and config is not None:
            url = config.urls.ledger_production
        return cls(url, os.environ.get("RISKGATE_ID_TOKEN", "").strip() or None)

    @property
    def enabled(self) -> bool:
        return self.base_url is not None

    def decision_url(self, mr_iid: int) -> str | None:
        """The Ledger's HTML page for a decision (evidence link for summaries)."""
        return f"{self.base_url}/decisions/{int(mr_iid)}" if self.base_url else None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> LedgerClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ API

    def record_decision(self, decision: dict) -> dict | None:
        return _as_dict(self._write("POST", "/api/decisions", decision))

    def update_outcome(
        self,
        mr_iid: int,
        outcome: str,
        detail: str = "",
        links: dict | None = None,
        release: str | None = None,
    ) -> dict | None:
        body: dict[str, Any] = {"outcome": outcome, "detail": detail}
        if links:
            body["links"] = links
        if release:
            body["release"] = release
        return _as_dict(self._write("PATCH", f"/api/decisions/{int(mr_iid)}", body))

    def get_decision(self, mr_iid: int) -> dict | None:
        return _as_dict(self._call("GET", f"/api/decisions/{int(mr_iid)}", missing_ok=True))

    def list_decisions(self, limit: int = DEFAULT_LIMIT) -> list[dict]:
        data = self._call("GET", "/api/decisions", params={"limit": int(limit)})
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def area_trust(self, paths: list[str]) -> dict | None:
        """``GET /api/trust`` for the areas of ``paths`` (one representative path per area is sent)."""
        representatives = _one_path_per_area(paths)
        if not representatives:
            return {"areas": [], "max_failure_rate": 0.0}
        return _as_dict(self._call("GET", "/api/trust", params={"paths": ",".join(representatives)}))

    # ------------------------------------------------------------------ plumbing

    def _write(self, method: str, path: str, body: dict) -> Any | None:
        if self.enabled and self.token is None:
            log.warning("RISKGATE_ID_TOKEN is not set; not sending %s %s to the Ledger", method, path)
            return None
        return self._call(method, path, json=body)

    def _call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        missing_ok: bool = False,
    ) -> Any | None:
        if self.base_url is None:
            log.debug("Ledger URL not configured; skipping %s %s", method, path)
            return None
        response = self._request(method, f"{self.base_url}{path}", params, json)
        if response is None:
            return None
        if missing_ok and response.status_code == 404:
            log.info("Ledger has no record for %s", path)
            return None
        if response.is_error:
            log.warning(
                "Ledger %s %s returned HTTP %s: %s",
                method,
                path,
                response.status_code,
                " ".join(response.text.split())[:300],
            )
            return None
        try:
            return response.json()
        except ValueError:
            log.warning("Ledger %s %s returned invalid JSON", method, path)
            return None

    def _request(
        self, method: str, url: str, params: dict[str, Any] | None, json: Any
    ) -> httpx.Response | None:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        attempt = 0
        while True:
            can_retry = attempt < self._retries
            try:
                response = self._http.request(method, url, params=params, json=json, headers=headers)
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                if can_retry and method == "GET" and isinstance(exc, httpx.TransportError):
                    self._sleep(self._backoff_seconds * (2**attempt))
                    attempt += 1
                    continue
                log.warning("Ledger %s %s failed: %s: %s", method, url, type(exc).__name__, exc)
                return None
            status = response.status_code
            if can_retry and (status == 429 or (method == "GET" and status in RETRY_STATUSES)):
                self._sleep(self._backoff_seconds * (2**attempt))
                attempt += 1
                continue
            return response


def _as_dict(value: Any) -> dict | None:
    return value if isinstance(value, dict) else None


def _one_path_per_area(paths: Iterable[str]) -> list[str]:
    chosen: dict[str, str] = {}
    for path in paths:
        normalized = normalize_path(path)
        if normalized:
            chosen.setdefault(area_of(normalized), normalized)
    return [chosen[area] for area in sorted(chosen)]
