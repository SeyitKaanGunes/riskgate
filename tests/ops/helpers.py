"""Test doubles for the ops workstream: an in-process ASGI transport and fake backends."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import anyio.from_thread
import httpx

OPS_URL = "http://localhost"
READER_KEY = "r" * 40
OPERATOR_KEY = "o" * 40
OPS_KEYS = f"alice:reader:{READER_KEY},bob:operator:{OPERATOR_KEY}"


class SyncASGITransport(httpx.BaseTransport):
    """Serve an ASGI app (lifespan included) on a background event loop for a synchronous ``httpx.Client``."""

    def __init__(self, app: Any) -> None:
        self._stack = contextlib.ExitStack()
        self._portal = self._stack.enter_context(anyio.from_thread.start_blocking_portal())
        self._stack.enter_context(self._portal.wrap_async_context_manager(app.router.lifespan_context(app)))
        self._transport = httpx.ASGITransport(app=app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read()

        async def send() -> tuple[int, httpx.Headers, bytes]:
            forwarded = httpx.Request(request.method, request.url, headers=request.headers, content=body)
            response = await self._transport.handle_async_request(forwarded)
            return response.status_code, response.headers, await response.aread()

        status, headers, content = self._portal.call(send)
        return httpx.Response(status, headers=headers, content=content, request=request)

    def close(self) -> None:
        self._stack.close()


def traffic(revision: str, percent: int, tag: str | None = None) -> dict[str, Any]:
    return {"revision": revision, "percent": percent, "tag": tag, "uri": None, "latest": False}


class FakeOps:
    """A CloudRun stand-in recording calls; metrics are per revision."""

    def __init__(
        self, entries: list[dict[str, Any]], metrics: dict[str, dict[str, Any]] | None = None
    ) -> None:
        self.entries = entries
        self.metrics = metrics or {}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail_with: Exception | None = None

    def _record(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        if self.fail_with is not None:
            raise self.fail_with

    def current_traffic(self, env: str) -> dict[str, Any]:
        self._record("current_traffic", env)
        stable = next((e["revision"] for e in self.entries if e["percent"] and e["tag"] != "canary"), None)
        return {"env": env, "service": "riskgate-ledger", "traffic": self.entries, "stable_revision": stable}

    def list_revisions(self, env: str, limit: int = 10) -> list[dict[str, Any]]:
        self._record("list_revisions", env, limit)
        return [{"name": e["revision"], "traffic_percent": e["percent"]} for e in self.entries][:limit]

    def revision_metrics(self, env: str, revision: str, minutes: int) -> dict[str, Any]:
        self._record("revision_metrics", env, revision, minutes)
        return self.metrics.get(
            revision, {"requests": 0, "errors_5xx": 0, "error_ratio": 0.0, "p95_ms": None}
        )

    def rollback(self, env: str, to_revision: str | None = None) -> dict[str, Any]:
        self._record("rollback", env, to_revision)
        return {"action": "rollback", "env": env, "to_revision": to_revision or "riskgate-ledger-001"}

    def shift_traffic(self, env: str, revision: str, percent: int) -> dict[str, Any]:
        self._record("shift_traffic", env, revision, percent)
        return {"action": "shift_traffic", "revision": revision, "percent": percent}

    def promote(self, env: str, revision: str) -> dict[str, Any]:
        self._record("promote", env, revision)
        return {"action": "promote", "revision": revision}

    def deploy_revision(self, env: str, image: str, **kwargs: Any) -> dict[str, Any]:
        self._record("deploy_revision", env, image, kwargs)
        tag = kwargs.get("tag")
        return {
            "revision": "riskgate-ledger-new",
            "url": "https://riskgate-ledger.example.run.app",
            "tag_url": f"https://{tag}---riskgate-ledger.example.run.app" if tag else None,
            "previous_stable": "riskgate-ledger-001",
        }


class FakeLedger:
    def __init__(self, decisions: dict[int, dict[str, Any]] | None = None, trust: dict | None = None) -> None:
        self.decisions = decisions or {}
        self.trust = trust
        self.trust_calls: list[list[str]] = []

    def get_decision(self, mr_iid: int) -> dict[str, Any] | None:
        return self.decisions.get(mr_iid)

    def area_trust(self, paths: list[str]) -> dict[str, Any] | None:
        self.trust_calls.append(paths)
        return self.trust


def point(*, int64: int = 0, double: float = 0.0) -> SimpleNamespace:
    return SimpleNamespace(value=SimpleNamespace(int64_value=int64, double_value=double))


def series(points: list[SimpleNamespace], **labels: str) -> SimpleNamespace:
    return SimpleNamespace(points=points, metric=SimpleNamespace(labels=labels))


def jsonrpc(method: str, params: dict[str, Any] | None = None, request_id: int | None = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return message


MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


def raising(exc: Exception) -> Callable[..., Any]:
    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise exc

    return fail
