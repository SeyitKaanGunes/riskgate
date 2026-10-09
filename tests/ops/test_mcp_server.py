"""riskgate-ops MCP server, exercised in-process over Streamable HTTP."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import rsa

from riskgate import auth
from riskgate.ops import mcp_server
from riskgate.ops.gcp import GcpError
from riskgate.ops.mcp_client import McpClientError, call_tool
from riskgate.ops.mcp_server import OpsConfigError, OpsSettings, parse_ops_keys
from riskgate.policy import Policy

from .helpers import MCP_HEADERS, OPERATOR_KEY, OPS_URL, READER_KEY, FakeLedger, FakeOps, jsonrpc

TOOLS = [
    "explain_policy",
    "get_area_trust",
    "get_decision",
    "get_service_health",
    "get_traffic",
    "list_revisions",
    "rollback",
]


def call(
    client: httpx.Client, token: str | None, tool: str, args: dict[str, Any] | None = None
) -> dict[str, Any]:
    return call_tool(OPS_URL, token, tool, args or {}, client=client)


def post(
    client: httpx.Client, message: dict[str, Any], token: str | None = READER_KEY, **headers: str
) -> httpx.Response:
    auth_header = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/mcp", json=message, headers={**MCP_HEADERS, **auth_header, **headers})


# --------------------------------------------------------------------------- settings


def test_parse_ops_keys() -> None:
    keys = parse_ops_keys(f" alice:reader:{READER_KEY} , bob:operator:{OPERATOR_KEY},")
    assert [(k.name, k.scope, k.scopes) for k in keys] == [
        ("alice", "reader", ("reader",)),
        ("bob", "operator", ("reader", "operator")),
    ]
    assert READER_KEY not in repr(keys)
    assert parse_ops_keys(None) == ()
    assert parse_ops_keys(f"carol:reader:{'x:' * 20}")[0].secret == "x:" * 20


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("justasecret", "entry 1 must look like name:scope:secret"),
        (f"alice:admin:{READER_KEY}", "entry 1 \\(alice\\): scope must be reader or operator"),
        (
            f"alice:reader:{READER_KEY},bob:operator:short",
            "entry 2 \\(bob\\): the secret must be at least 32",
        ),
    ],
)
def test_parse_ops_keys_rejects_bad_entries_without_echoing_secrets(value: str, message: str) -> None:
    with pytest.raises(OpsConfigError, match=message) as excinfo:
        parse_ops_keys(value)
    assert READER_KEY not in str(excinfo.value)
    assert "short" not in str(excinfo.value)


def test_allowed_hosts_accept_bare_and_ported_forms() -> None:
    hosts = mcp_server.allowed_hosts(
        ["riskgate-ops-123.us-central1.run.app", "https://Legacy-xyz.a.run.app/", "proxy.internal:8443", ""],
        "https://riskgate-ops-123.us-central1.run.app",
    )
    assert hosts == (
        "riskgate-ops-123.us-central1.run.app",
        "riskgate-ops-123.us-central1.run.app:*",
        "legacy-xyz.a.run.app",
        "legacy-xyz.a.run.app:*",
        "proxy.internal:8443",
        "localhost",
        "localhost:*",
        "127.0.0.1",
        "127.0.0.1:*",
        "[::1]",
        "[::1]:*",
    )


def test_settings_from_env(tmp_path: Path) -> None:
    config = tmp_path / "config.yml"
    config.write_text("version: 1\nurls:\n  ops: https://from-config.run.app/mcp/\n", encoding="utf-8")
    env = {
        "RISKGATE_OIDC_AUDIENCE": "riskgate-test",
        "RISKGATE_ALLOWED_PROJECT_IDS": "123, 456",
        "RISKGATE_OPS_KEYS": f"alice:reader:{READER_KEY}",
        "RISKGATE_MCP_ALLOWED_HOSTS": "extra.example",
        "RISKGATE_DRY_RUN": "1",
        "PORT": "9090",
    }
    settings = OpsSettings.from_env(env, config_path=str(config), policy_path="p.yml")
    assert settings.public_url == "https://from-config.run.app"
    assert settings.audience == "riskgate-test"
    assert settings.issuer == "https://gitlab.com"
    assert settings.allowed_project_ids == frozenset({"123", "456"})
    assert [k.name for k in settings.ops_keys] == ["alice"]
    assert settings.allowed_hosts[:4] == (
        "extra.example",
        "extra.example:*",
        "from-config.run.app",
        "from-config.run.app:*",
    )
    assert (settings.dry_run, settings.port, settings.policy_path) == (True, 9090, "p.yml")
    overridden = OpsSettings.from_env({"RISKGATE_OPS_URL": "https://env.run.app"}, config_path=str(config))
    assert overridden.public_url == "https://env.run.app"
    assert overridden.dry_run is False
    with pytest.raises(OpsConfigError, match="PORT must be an integer"):
        OpsSettings.from_env({"PORT": "http"}, config_path=str(config))


# --------------------------------------------------------------------------- HTTP surface


def test_health_needs_no_token(mcp_client: httpx.Client) -> None:
    response = mcp_client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["service"] == "riskgate-ops"


def test_mcp_without_or_with_a_bad_token_is_401(mcp_client: httpx.Client) -> None:
    missing = post(mcp_client, jsonrpc("tools/list"), token=None)
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"].startswith('Bearer error="invalid_token"')
    assert post(mcp_client, jsonrpc("tools/list"), token="not-a-key-and-not-a-jwt").status_code == 401


def test_dns_rebinding_protection(mcp_client: httpx.Client) -> None:
    assert post(mcp_client, jsonrpc("tools/list"), Host="evil.example").status_code == 421
    assert post(mcp_client, jsonrpc("tools/list"), Origin="https://evil.example").status_code == 403
    assert post(mcp_client, jsonrpc("tools/list"), Origin="http://localhost:6274").status_code == 200


def test_tools_list(mcp_client: httpx.Client) -> None:
    response = post(mcp_client, jsonrpc("tools/list"))
    assert response.status_code == 200
    tools = {tool["name"]: tool for tool in response.json()["result"]["tools"]}
    assert sorted(tools) == TOOLS
    assert tools["rollback"]["annotations"]["destructiveHint"] is True
    assert tools["get_traffic"]["annotations"]["readOnlyHint"] is True
    environment = tools["get_service_health"]["inputSchema"]["properties"]["environment"]
    assert environment["enum"] == ["staging", "production", "ops"]


def test_protected_resource_metadata_points_at_our_own_origin(
    make_mcp_client: Callable[..., httpx.Client], settings: OpsSettings, fake_ops: FakeOps
) -> None:
    public = OpsSettings(
        ops_keys=settings.ops_keys,
        public_url="https://ops.example.run.app",
        allowed_hosts=mcp_server.allowed_hosts((), "https://ops.example.run.app"),
    )
    client = make_mcp_client(public, gcp=fake_ops)
    unauthorized = post(client, jsonrpc("tools/list"), token=None)
    assert "/.well-known/oauth-protected-resource/mcp" in unauthorized.headers["www-authenticate"]
    metadata = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert metadata["resource"] == "https://ops.example.run.app/mcp"
    assert metadata["authorization_servers"] == ["https://ops.example.run.app"]


# --------------------------------------------------------------------------- read tools


def test_reader_reads_traffic_and_revisions(mcp_client: httpx.Client, fake_ops: FakeOps) -> None:
    traffic = call(mcp_client, READER_KEY, "get_traffic", {"environment": "production"})
    assert traffic["stable_revision"] == "riskgate-ledger-001"
    revisions = call(mcp_client, READER_KEY, "list_revisions", {"environment": "staging"})
    assert [r["name"] for r in revisions["result"]] == ["riskgate-ledger-001", "riskgate-ledger-002"]
    assert ("list_revisions", ("staging", 10)) in fake_ops.calls


def test_service_health_judges_every_serving_revision(
    mcp_client: httpx.Client, fake_ops: FakeOps, policy: Policy
) -> None:
    health = call(mcp_client, READER_KEY, "get_service_health", {"environment": "production", "minutes": 8})
    assert health["status"] == "degraded"
    assert [(r["revision"], r["status"]) for r in health["revisions"]] == [
        ("riskgate-ledger-001", "healthy"),
        ("riskgate-ledger-002", "degraded"),
    ]
    assert health["thresholds"] == {
        "max_error_ratio": policy.rollout.max_error_ratio.low_risk,
        "max_p95_ms": policy.rollout.max_p95_ms,
        "min_requests": policy.rollout.min_requests,
    }
    assert ("revision_metrics", ("production", "riskgate-ledger-002", 8)) in fake_ops.calls


def test_service_health_for_one_revision(mcp_client: httpx.Client, fake_ops: FakeOps) -> None:
    health = call(
        mcp_client,
        READER_KEY,
        "get_service_health",
        {"environment": "production", "revision": "riskgate-ledger-001"},
    )
    assert health["status"] == "healthy"
    assert [r["revision"] for r in health["revisions"]] == ["riskgate-ledger-001"]
    assert health["window_minutes"] == 10


def test_service_health_without_traffic_data_is_inconclusive(
    mcp_client: httpx.Client, fake_ops: FakeOps
) -> None:
    fake_ops.metrics = {}
    assert (
        call(mcp_client, READER_KEY, "get_service_health", {"environment": "production"})["status"]
        == "inconclusive"
    )


def test_invalid_arguments_and_backend_errors_reach_the_model(
    mcp_client: httpx.Client, fake_ops: FakeOps
) -> None:
    with pytest.raises(McpClientError, match="invalid revision name"):
        call(
            mcp_client,
            READER_KEY,
            "get_service_health",
            {"environment": "production", "revision": 'x" OR "1'},
        )
    with pytest.raises(McpClientError, match="minutes"):
        call(mcp_client, READER_KEY, "get_service_health", {"environment": "production", "minutes": 0})
    with pytest.raises(McpClientError, match="environment"):
        call(mcp_client, READER_KEY, "get_traffic", {"environment": "dev"})
    fake_ops.fail_with = GcpError("reading service failed: 403 caller lacks run.services.get")
    with pytest.raises(McpClientError, match="403 caller lacks run.services.get"):
        call(mcp_client, READER_KEY, "get_traffic", {"environment": "production"})


def test_unexpected_errors_do_not_leak_details(mcp_client: httpx.Client, fake_ops: FakeOps) -> None:
    fake_ops.fail_with = RuntimeError("internal secret detail")
    with pytest.raises(McpClientError) as excinfo:
        call(mcp_client, READER_KEY, "get_traffic", {"environment": "production"})
    assert "internal secret detail" not in str(excinfo.value)


def test_ledger_tools(mcp_client: httpx.Client, fake_ledger: FakeLedger) -> None:
    assert call(mcp_client, READER_KEY, "get_decision", {"mr_iid": 12})["autonomy"] == "hands-off"
    with pytest.raises(McpClientError, match="No decision for !13"):
        call(mcp_client, READER_KEY, "get_decision", {"mr_iid": 13})
    trust = call(mcp_client, READER_KEY, "get_area_trust", {"paths": ["src/riskgate/cli.py", "README.md"]})
    assert trust["max_failure_rate"] == 0.14
    assert fake_ledger.trust_calls == [["src/riskgate/cli.py", "README.md"]]
    fake_ledger.trust = None
    with pytest.raises(McpClientError, match="did not return area trust"):
        call(mcp_client, READER_KEY, "get_area_trust", {"paths": ["x.py"]})
    with pytest.raises(McpClientError, match="paths"):
        call(mcp_client, READER_KEY, "get_area_trust", {"paths": []})


def test_explain_policy(mcp_client: httpx.Client, policy: Policy) -> None:
    explained = call(mcp_client, READER_KEY, "explain_policy")
    assert explained["sha256"] == policy.sha256
    assert explained["autonomy_levels"] == ["hands-off", "supervised", "assisted"]
    assert explained["thresholds"] == policy.raw["thresholds"]
    assert "self-modification" in [rule["name"] for rule in explained["hard_rules"]]
    assert set(explained) >= {"weights", "severity_weights", "rollout", "bias", "disagreement"}


# --------------------------------------------------------------------------- rollback


def test_reader_cannot_roll_back(mcp_client: httpx.Client, fake_ops: FakeOps) -> None:
    with pytest.raises(McpClientError, match="needs the operator scope"):
        call(mcp_client, READER_KEY, "rollback", {"environment": "production"})
    assert not [c for c in fake_ops.calls if c[0] == "rollback"]


def test_operator_rolls_back_production_with_an_audit_line(
    mcp_client: httpx.Client, fake_ops: FakeOps, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="riskgate.ops.mcp_server")
    result = call(
        mcp_client,
        OPERATOR_KEY,
        "rollback",
        {"environment": "production", "to_revision": "riskgate-ledger-001", "reason": "canary 5xx at 25%"},
    )
    assert result == {
        "action": "rollback",
        "env": "production",
        "to_revision": "riskgate-ledger-001",
        "by": "key:bob",
        "reason": "canary 5xx at 25%",
    }
    assert ("rollback", ("production", "riskgate-ledger-001")) in fake_ops.calls
    audit = [r.getMessage() for r in caplog.records if "riskgate-ops audit" in r.getMessage()]
    assert len(audit) == 1
    event = json.loads(audit[0].split("audit ", 1)[1])
    assert event == {
        "by": "key:bob",
        "dry_run": False,
        "environment": "production",
        "event": "rollback",
        "reason": "canary 5xx at 25%",
        "to_revision": "riskgate-ledger-001",
    }


@pytest.mark.parametrize("environment", ["staging", "ops"])
def test_rollback_is_production_only(mcp_client: httpx.Client, fake_ops: FakeOps, environment: str) -> None:
    with pytest.raises(McpClientError, match="rollback is limited to production"):
        call(mcp_client, OPERATOR_KEY, "rollback", {"environment": environment})
    assert not [c for c in fake_ops.calls if c[0] == "rollback"]


# --------------------------------------------------------------------------- GitLab ID tokens


def principal(*scopes: str) -> auth.Principal:
    return auth.Principal(
        kind="gitlab_oidc",
        subject="project_path:group/riskgate:ref_type:branch:ref:main",
        project_id="123",
        ref_protected="operator" in scopes,
        job_source=None,
        scopes=frozenset(scopes),
    )


def test_gitlab_tokens_are_checked_by_verify_bearer(
    monkeypatch: pytest.MonkeyPatch, mcp_client: httpx.Client, fake_ops: FakeOps
) -> None:
    seen: list[dict[str, Any]] = []

    def verify_bearer(token: str | None, **kwargs: Any) -> auth.Principal | None:
        seen.append({"token": token, **kwargs})
        return {"protected.jwt.x": principal("write", "operator"), "branch.jwt.x": principal("write")}.get(
            token or ""
        )

    monkeypatch.setattr(auth, "verify_bearer", verify_bearer)
    result = call(mcp_client, "protected.jwt.x", "rollback", {"environment": "production"})
    assert result["by"] == "gitlab-ci:project_path:group/riskgate:ref_type:branch:ref:main"
    assert seen[0] == {
        "token": "protected.jwt.x",
        "audience": "riskgate",
        "allowed_project_ids": frozenset({"123"}),
        "static_tokens": (),
        "issuer": "https://gitlab.com",
    }
    assert call(mcp_client, "branch.jwt.x", "get_traffic", {"environment": "production"})["service"]
    with pytest.raises(McpClientError, match="needs the operator scope"):
        call(mcp_client, "branch.jwt.x", "rollback", {"environment": "production"})
    with pytest.raises(McpClientError, match="HTTP 401"):
        call(mcp_client, "unknown.jwt.x", "get_traffic", {"environment": "production"})


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def id_token(key: rsa.RSAPrivateKey, **claims: Any) -> str:
    now = int(time.time())
    body = {
        "iss": "https://gitlab.com",
        "aud": "riskgate",
        "sub": "project_path:group/riskgate:ref_type:branch:ref:main",
        "project_id": "123",
        "ref_protected": "true",
        "iat": now,
        "exp": now + 300,
        **claims,
    }
    return jwt.encode(body, key, algorithm="RS256", headers={"kid": "k1"})


def test_real_gitlab_id_token_end_to_end(
    monkeypatch: pytest.MonkeyPatch, mcp_client: httpx.Client, signing_key: rsa.RSAPrivateKey
) -> None:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    cache = auth.JwksCache(
        "https://gitlab.com/oauth/discovery/keys", fetcher=lambda _url: {"keys": [jwk | {"kid": "k1"}]}
    )
    monkeypatch.setattr(auth, "default_jwks", lambda issuer=auth.DEFAULT_ISSUER: cache)
    assert call(mcp_client, id_token(signing_key), "rollback", {"environment": "production"})["to_revision"]
    with pytest.raises(McpClientError, match="HTTP 401"):
        call(
            mcp_client, id_token(signing_key, project_id="999"), "get_traffic", {"environment": "production"}
        )
    with pytest.raises(McpClientError, match="HTTP 401"):
        call(
            mcp_client,
            id_token(signing_key, aud="someone-else"),
            "get_traffic",
            {"environment": "production"},
        )


# --------------------------------------------------------------------------- default backends


def test_default_backends_in_dry_run(
    make_mcp_client: Callable[..., httpx.Client],
    settings: OpsSettings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    dry = OpsSettings(
        ops_keys=settings.ops_keys,
        dry_run=True,
        policy_path=settings.policy_path,
        config_path=settings.config_path,
    )
    client = make_mcp_client(dry)
    caplog.set_level(logging.WARNING, logger="riskgate.ops.mcp_server")
    traffic = call(client, READER_KEY, "get_traffic", {"environment": "production"})
    assert traffic["dry_run"] is True
    health = call(client, READER_KEY, "get_service_health", {"environment": "production"})
    assert health["status"] == "inconclusive"
    rollback = call(client, OPERATOR_KEY, "rollback", {"environment": "production", "reason": "drill"})
    assert rollback["dry_run"] is True
    assert '"dry_run": true' in caplog.text
    assert call(client, READER_KEY, "explain_policy")["version"] == 1
    with pytest.raises(McpClientError, match="Ledger URL is not configured"):
        call(client, READER_KEY, "get_decision", {"mr_iid": 12})

    monkeypatch.setenv("RISKGATE_LEDGER_URL", "https://ledger.example")
    client = make_mcp_client(dry)
    with respx.mock(assert_all_called=True) as router:
        router.get("https://ledger.example/api/decisions/12").respond(
            json={"score": 0.4, "autonomy": "supervised"}
        )
        assert call(client, READER_KEY, "get_decision", {"mr_iid": 12})["autonomy"] == "supervised"


def test_missing_policy_is_reported(
    make_mcp_client: Callable[..., httpx.Client], settings: OpsSettings, fake_ops: FakeOps, tmp_path: Path
) -> None:
    broken = OpsSettings(ops_keys=settings.ops_keys, policy_path=str(tmp_path / "missing.yml"))
    client = make_mcp_client(broken, gcp=fake_ops)
    with pytest.raises(McpClientError, match="cannot read policy file"):
        call(client, READER_KEY, "explain_policy")
    with pytest.raises(McpClientError, match="cannot read policy file"):
        call(client, READER_KEY, "get_service_health", {"environment": "production"})


def test_server_without_credentials_warns(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="riskgate.ops.mcp_server")
    mcp_server.build_server(OpsSettings())
    assert "accepts no credentials" in caplog.text


def test_serve_runs_uvicorn_on_all_interfaces(monkeypatch: pytest.MonkeyPatch, settings: OpsSettings) -> None:
    import uvicorn

    captured: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: captured.update(kwargs, app=app))
    mcp_server.serve(settings)
    assert captured["host"] == "0.0.0.0"  # noqa: S104 - Cloud Run requires binding all interfaces
    assert captured["port"] == 8080
    assert captured["proxy_headers"] is True
    assert captured["forwarded_allow_ips"] == "*"
