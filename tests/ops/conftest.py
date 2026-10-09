from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from riskgate.config import Config, GcpConfig
from riskgate.ops.mcp_server import OpsSettings, build_server, parse_ops_keys
from riskgate.policy import Policy, load_policy

from .helpers import OPS_KEYS, OPS_URL, FakeLedger, FakeOps, SyncASGITransport, traffic


@pytest.fixture
def policy(repo_root: Path) -> Policy:
    return load_policy(repo_root / ".riskgate" / "policy.yml")


@pytest.fixture
def config() -> Config:
    return Config(gcp=GcpConfig(enabled=True, project_id="riskgate-demo", region="us-central1"))


@pytest.fixture
def settings(repo_root: Path) -> OpsSettings:
    return OpsSettings(
        ops_keys=parse_ops_keys(OPS_KEYS),
        allowed_project_ids=frozenset({"123"}),
        policy_path=str(repo_root / ".riskgate" / "policy.yml"),
        config_path=str(repo_root / ".riskgate" / "config.yml"),
    )


@pytest.fixture
def fake_ops() -> FakeOps:
    return FakeOps(
        [traffic("riskgate-ledger-001", 90), traffic("riskgate-ledger-002", 10, "canary")],
        metrics={
            "riskgate-ledger-001": {"requests": 400, "errors_5xx": 0, "error_ratio": 0.0, "p95_ms": 120.0},
            "riskgate-ledger-002": {"requests": 60, "errors_5xx": 15, "error_ratio": 0.25, "p95_ms": 140.0},
        },
    )


@pytest.fixture
def fake_ledger() -> FakeLedger:
    return FakeLedger(
        decisions={12: {"schema": "riskgate.decision/v1", "score": 0.231, "autonomy": "hands-off"}},
        trust={"areas": [{"area": "src/riskgate", "successes": 4, "failures": 1}], "max_failure_rate": 0.14},
    )


@pytest.fixture
def make_mcp_client() -> Iterator[Callable[..., httpx.Client]]:
    """Build an in-process riskgate-ops app and an httpx client bound to it."""
    clients: list[httpx.Client] = []

    def make(settings: OpsSettings, **backends: Any) -> httpx.Client:
        _server, app = build_server(settings, **backends)
        client = httpx.Client(transport=SyncASGITransport(app), base_url=OPS_URL)
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close()


@pytest.fixture
def mcp_client(
    make_mcp_client: Callable[..., httpx.Client],
    settings: OpsSettings,
    fake_ops: FakeOps,
    fake_ledger: FakeLedger,
    policy: Policy,
) -> httpx.Client:
    return make_mcp_client(settings, gcp=fake_ops, ledger=fake_ledger, policy=policy)
