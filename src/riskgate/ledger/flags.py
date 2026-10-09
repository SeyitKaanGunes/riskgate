"""GitLab Feature Flags client for the Ledger (Unleash client API, polled).

GitLab serves ``GET {gitlab}/api/v4/feature_flags/unleash/{project_id}/client/features`` authenticated by
the ``UNLEASH-INSTANCEID`` header; ``UNLEASH-APPNAME`` is the environment name and selects the strategies
scoped to that environment. GitLab ignores client registration and metrics, so neither is sent.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger(__name__)

CALIBRATION_PANEL = "calibration-panel"
DEFAULT_INTERVAL_SECONDS = 60.0


@dataclass(frozen=True)
class Strategy:
    name: str
    parameters: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Feature:
    name: str
    enabled: bool
    strategies: tuple[Strategy, ...] = ()


def parse_features(document: Any) -> dict[str, Feature]:
    """Parse an Unleash ``client/features`` response; malformed entries are skipped."""
    if not isinstance(document, Mapping) or not isinstance(document.get("features"), list):
        raise ValueError("feature flag response has no 'features' list")
    features: dict[str, Feature] = {}
    for item in document["features"]:
        if not isinstance(item, Mapping) or not isinstance(item.get("name"), str):
            continue
        strategies = tuple(
            Strategy(name=str(s.get("name", "")), parameters=s.get("parameters") or {})
            for s in item.get("strategies") or []
            if isinstance(s, Mapping)
        )
        features[item["name"]] = Feature(item["name"], bool(item.get("enabled")), strategies)
    return features


def is_feature_enabled(feature: Feature, context: Mapping[str, str] | None = None) -> bool:
    """Evaluate a feature: on when it is enabled and any strategy matches (no strategies means on)."""
    if not feature.enabled:
        return False
    if not feature.strategies:
        return True
    ctx = context or {}
    return any(_strategy_matches(feature.name, s, ctx) for s in feature.strategies)


def _strategy_matches(feature_name: str, strategy: Strategy, ctx: Mapping[str, str]) -> bool:
    params = strategy.parameters
    group = str(params.get("groupId") or feature_name)
    if strategy.name == "default":
        return True
    if strategy.name == "gradualRolloutUserId":
        user_id = ctx.get("userId")
        return bool(user_id) and _bucket(group, str(user_id)) <= _percent(params.get("percentage"))
    if strategy.name == "flexibleRollout":
        return _flexible_rollout(group, params, ctx)
    return False  # unsupported strategies (userWithId, gitlabUserList, ...) never match


def _flexible_rollout(group: str, params: Mapping[str, Any], ctx: Mapping[str, str]) -> bool:
    percent = _percent(params.get("rollout"))
    stickiness = str(params.get("stickiness") or "default")
    if stickiness == "default":
        sticky = ctx.get("userId") or ctx.get("sessionId")
    elif stickiness == "random":
        sticky = None
    else:
        sticky = ctx.get(stickiness)
        if not sticky:
            return False
    if sticky:
        return _bucket(group, str(sticky)) <= percent
    return secrets.randbelow(100) + 1 <= percent


def _bucket(group: str, identifier: str) -> int:
    """Stable bucket in 1..100 for an identifier within a flag's group."""
    digest = hashlib.sha256(f"{group}:{identifier}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 100 + 1


def _percent(value: Any) -> int:
    try:
        return max(0, min(100, int(float(value))))
    except (TypeError, ValueError):
        return 0


class FlagClient:
    """Polls GitLab Feature Flags in a daemon thread and answers ``is_enabled`` from the last snapshot."""

    def __init__(
        self,
        gitlab_url: str,
        project_id: str,
        instance_id: str,
        app_name: str,
        *,
        interval: float = DEFAULT_INTERVAL_SECONDS,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = f"{gitlab_url.rstrip('/')}/api/v4/feature_flags/unleash/{project_id}/client/features"
        self.interval = interval
        self._http = httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={
                "UNLEASH-INSTANCEID": instance_id,
                "UNLEASH-APPNAME": app_name,
                "Accept": "application/json",
            },
        )
        self._features: dict[str, Feature] = {}
        self._loaded = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def loaded(self) -> bool:
        return self._loaded

    def refresh(self) -> bool:
        """Fetch the flags once. On failure the previous snapshot stays in use."""
        try:
            response = self._http.get(self.url)
            response.raise_for_status()
            features = parse_features(response.json())
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("feature flag refresh failed: %s", exc)
            return False
        with self._lock:
            self._features = features
            self._loaded = True
        return True

    def is_enabled(
        self, name: str, context: Mapping[str, str] | None = None, *, default: bool = True
    ) -> bool:
        with self._lock:
            feature = self._features.get(name)
        return default if feature is None else is_feature_enabled(feature, context)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll, name="riskgate-flags", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._http.close()

    def _poll(self) -> None:
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(self.interval)
