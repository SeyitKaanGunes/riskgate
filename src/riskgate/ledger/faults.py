"""Demo fault injection: make a share of ``/api/*`` reads fail so a canary analysis has something to catch."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Mapping

_REQUEST_ID_HEADERS = ("x-request-id", "x-cloud-trace-context")


class FaultInjector:
    """Decides per request id whether to fail; the same seed and id always give the same answer."""

    def __init__(self, rate: float, seed: str | None = None) -> None:
        if not 0.0 <= rate <= 1.0:
            raise ValueError(f"fault rate must be in [0, 1], got {rate}")
        self.rate = rate
        self._seed = seed if seed is not None else secrets.token_hex(8)

    @property
    def active(self) -> bool:
        return self.rate > 0.0

    def should_fail(self, request_id: str) -> bool:
        if self.rate <= 0.0:
            return False
        if self.rate >= 1.0:
            return True
        digest = hashlib.sha256(f"{self._seed}:{request_id}".encode()).digest()
        return int.from_bytes(digest[:8], "big") / 2**64 < self.rate


def request_id(headers: Mapping[str, str]) -> str:
    """The caller's request id, Cloud Run's per-request trace context, or a fresh random id."""
    for name in _REQUEST_ID_HEADERS:
        value = headers.get(name)
        if value:
            return value
    return uuid.uuid4().hex
