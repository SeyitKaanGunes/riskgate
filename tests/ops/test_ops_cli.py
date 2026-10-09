from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from riskgate.config import Config
from riskgate.ops import cli, gcp, mcp_server
from riskgate.ops.gcp import GcpError

from .helpers import FakeOps

ROLLOUT = {
    "canary_percent": 40,
    "bake_minutes": 3,
    "max_error_ratio": 0.04,
    "max_p95_ms": 1200,
    "min_requests": 30,
    "synthetic_rps": 500,
    "promotion": "auto",
}


@pytest.fixture
def config_path(repo_root: Path) -> str:
    return str(repo_root / ".riskgate" / "config.yml")


@pytest.fixture
def policy_path(repo_root: Path) -> str:
    return str(repo_root / ".riskgate" / "policy.yml")


@pytest.fixture
def factory_calls(monkeypatch: pytest.MonkeyPatch, fake_ops: FakeOps) -> list[tuple[Config, bool]]:
    """Route every command to ``fake_ops`` and record how the backend was built."""
    calls: list[tuple[Config, bool]] = []

    def make(config: Config, dry_run: bool) -> FakeOps:
        calls.append((config, dry_run))
        return fake_ops

    monkeypatch.setattr(cli, "make_cloud_run", make)
    return calls


@pytest.fixture
def http_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[Callable[[httpx.Request], httpx.Response]], list[str]]:
    """Serve synthetic load and smoke checks from a handler; returns the list of requested paths."""

    def install(handler: Callable[[httpx.Request], httpx.Response]) -> list[str]:
        seen: list[str] = []

        def record(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            return handler(request)

        monkeypatch.setattr(
            cli, "make_http_client", lambda: httpx.Client(transport=httpx.MockTransport(record))
        )
        return seen

    return install


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, Any]:
    code = cli.main(list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip().startswith(("{", "[")) else out


@pytest.fixture
def rollout_file(tmp_path: Path) -> Path:
    path = tmp_path / "rollout.json"
    path.write_text(json.dumps(ROLLOUT), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- deploy and traffic


def test_dry_run_canary_deploy_writes_the_dotenv(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, config_path: str
) -> None:
    dotenv = tmp_path / "out" / "deploy.env"
    code, result = run(
        capsys,
        "--dry-run",
        "--config",
        config_path,
        "deploy",
        "--env",
        "production",
        "--image",
        "registry.example/riskgate@sha256:abc",
        "--canary",
        "--revision-suffix",
        "p7",
        "--dotenv",
        str(dotenv),
    )
    assert code == 0
    assert result["dry_run"] is True
    assert dotenv.read_bytes().decode("utf-8") == (
        "RISKGATE_REVISION=riskgate-ledger-p7\n"
        "RISKGATE_REVISION_URL=https://canary---riskgate-ledger.dry-run.invalid\n"
        "RISKGATE_SERVICE_URL=https://riskgate-ledger.dry-run.invalid\n"
        "RISKGATE_STABLE_REVISION=\n"
    )


def test_deploy_passes_canary_flags_and_env_vars(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    fake_ops: FakeOps,
    factory_calls: list[tuple[Config, bool]],
    config_path: str,
) -> None:
    dotenv = tmp_path / "deploy.env"
    code, result = run(
        capsys,
        "deploy",
        "--config",
        config_path,
        "--env",
        "production",
        "--image",
        "img",
        "--canary",
        "--env-var",
        "RISKGATE_FAULT_RATE=0.3",
        "--env-var",
        "QUERY=a=b",
        "--dotenv",
        str(dotenv),
    )
    assert code == 0
    assert factory_calls[0][1] is False
    assert fake_ops.calls == [
        (
            "deploy_revision",
            (
                "production",
                "img",
                {
                    "tag": "canary",
                    "no_traffic": True,
                    "env_vars": {"RISKGATE_FAULT_RATE": "0.3", "QUERY": "a=b"},
                    "revision_suffix": None,
                },
            ),
        )
    ]
    assert result["revision"] == "riskgate-ledger-new"
    env = dict(line.split("=", 1) for line in dotenv.read_text(encoding="utf-8").splitlines())
    assert env == {
        "RISKGATE_REVISION": "riskgate-ledger-new",
        "RISKGATE_REVISION_URL": "https://canary---riskgate-ledger.example.run.app",
        "RISKGATE_SERVICE_URL": "https://riskgate-ledger.example.run.app",
        "RISKGATE_STABLE_REVISION": "riskgate-ledger-001",
    }


def test_full_deploy_points_the_revision_url_at_the_service(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, factory_calls: list[tuple[Config, bool]]
) -> None:
    dotenv = tmp_path / "deploy.env"
    assert run(capsys, "deploy", "--env", "staging", "--image", "img", "--dotenv", str(dotenv))[0] == 0
    assert "RISKGATE_REVISION_URL=https://riskgate-ledger.example.run.app\n" in dotenv.read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["deploy", "--env", "production", "--image", "img", "--env-var", "1BAD=x"],
        ["deploy", "--env", "production", "--image", "img", "--env-var", "NOVALUE"],
        ["deploy", "--env", "dev", "--image", "img"],
        ["shift", "--env", "production", "--revision", "Bad_Name", "--percent", "10"],
        ["shift", "--env", "production", "--revision", "svc-002", "--percent", "101"],
        ["shift", "--env", "production", "--revision", "svc-002", "--percent", "ten"],
        [
            "analyze",
            "--env",
            "production",
            "--revision",
            "svc-002",
            "--url",
            "u",
            "--rollout",
            "r",
            "--paths",
            ",",
        ],
        [],
    ],
)
def test_usage_errors_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main(argv)
    assert excinfo.value.code == 2


def test_shift_promote_and_rollback(
    capsys: pytest.CaptureFixture[str], fake_ops: FakeOps, factory_calls: list[tuple[Config, bool]]
) -> None:
    assert run(capsys, "shift", "--env", "production", "--revision", "svc-002", "--percent", "25")[1] == {
        "action": "shift_traffic",
        "revision": "svc-002",
        "percent": 25,
    }
    assert run(capsys, "promote", "--env", "production", "--revision", "svc-002")[0] == 0
    assert run(capsys, "rollback", "--env", "production")[1]["to_revision"] == "riskgate-ledger-001"
    assert (
        run(capsys, "rollback", "--env", "production", "--to-revision", "svc-000")[1]["to_revision"]
        == "svc-000"
    )
    assert [c[0] for c in fake_ops.calls] == ["shift_traffic", "promote", "rollback", "rollback"]
    assert fake_ops.calls[-1] == ("rollback", ("production", "svc-000"))


def test_dry_run_from_the_environment(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, config_path: str
) -> None:
    monkeypatch.setenv("RISKGATE_DRY_RUN", "1")
    monkeypatch.setenv(gcp.STABLE_REVISION_ENV, "riskgate-ledger-007")
    code, result = run(capsys, "--config", config_path, "rollback", "--env", "production")
    assert code == 0
    assert result["dry_run"] is True
    assert result["to_revision"] == "riskgate-ledger-007"


def test_gcp_errors_exit_1_with_a_message(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    empty_config = tmp_path / "config.yml"
    empty_config.write_text("version: 1\n", encoding="utf-8")
    code, _ = run(
        capsys, "--config", str(empty_config), "promote", "--env", "production", "--revision", "svc-002"
    )
    assert code == 1
    assert "promote failed: gcp.project_id is empty" in caplog.text


def test_write_dotenv_rejects_multiline_values(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="single line"):
        cli.write_dotenv(tmp_path / "x.env", {"A": "one\ntwo"})


# --------------------------------------------------------------------------- analyze


def test_analyze_healthy_with_monitoring(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    rollout_file: Path,
    fake_ops: FakeOps,
    factory_calls: list[tuple[Config, bool]],
    http_handler: Callable[..., list[str]],
    policy_path: str,
) -> None:
    seen = http_handler(lambda request: httpx.Response(200))
    fake_ops.metrics["svc-002"] = {"requests": 80, "errors_5xx": 1, "error_ratio": 0.0125, "p95_ms": 300.0}
    out = tmp_path / "analysis.json"
    code, analysis = run(
        capsys,
        "--policy",
        policy_path,
        "analyze",
        "--env",
        "production",
        "--revision",
        "svc-002",
        "--url",
        "https://canary---svc.run.app",
        "--rollout",
        str(rollout_file),
        "--load-seconds",
        "0.1",
        "--out",
        str(out),
    )
    assert code == 0
    assert analysis == json.loads(out.read_text(encoding="utf-8"))
    assert analysis["verdict"]["status"] == "healthy"
    assert analysis["synthetic"]["requests"] == 50
    assert analysis["metrics"]["requests"] == 80
    assert analysis["window_minutes"] == 3
    assert analysis["thresholds"] == {"max_error_ratio": 0.04, "max_p95_ms": 1200, "min_requests": 30}
    assert analysis["paths"] == ["/health", "/version", "/api/stats"]
    assert set(seen) == {"/health", "/version", "/api/stats"}
    # the metrics window reaches back over Cloud Monitoring's ingestion delay
    assert fake_ops.calls == [("revision_metrics", ("production", "svc-002", 3 + cli.METRICS_LAG_MINUTES))]


def test_analyze_degraded_exits_3(
    capsys: pytest.CaptureFixture[str],
    rollout_file: Path,
    factory_calls: list[tuple[Config, bool]],
    http_handler: Callable[..., list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    http_handler(lambda request: httpx.Response(500 if request.url.path.startswith("/api") else 200))
    code, analysis = run(
        capsys,
        "--dry-run",
        "analyze",
        "--env",
        "production",
        "--revision",
        "svc-002",
        "--url",
        "http://localhost:8080",
        "--rollout",
        str(rollout_file),
        "--minutes",
        "1",
        "--load-seconds",
        "0.1",
        "--paths",
        "/health,/api/stats",
    )
    assert code == cli.EXIT_DEGRADED == 3
    assert analysis["verdict"]["status"] == "degraded"
    assert analysis["metrics"] is None
    assert analysis["dry_run"] is True
    assert factory_calls == []  # dry-run: Cloud Monitoring is not queried
    assert "is degraded" in caplog.text


def test_analyze_inconclusive_exits_4(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    fake_ops: FakeOps,
    factory_calls: list[tuple[Config, bool]],
    http_handler: Callable[..., list[str]],
) -> None:
    http_handler(lambda request: httpx.Response(200))
    fake_ops.fail_with = GcpError("monitoring.timeSeries.list denied")
    decision = tmp_path / "decision.json"
    decision.write_text(
        json.dumps({"score": 0.5, "rollout": ROLLOUT | {"synthetic_rps": 50}}), encoding="utf-8"
    )
    code, analysis = run(
        capsys,
        "analyze",
        "--env",
        "production",
        "--revision",
        "svc-002",
        "--url",
        "https://canary---svc.run.app",
        "--rollout",
        str(decision),
        "--load-seconds",
        "0.1",
        "--paths",
        "/health",
    )
    assert code == cli.EXIT_INCONCLUSIVE == 4
    assert analysis["synthetic"]["requests"] == 5
    assert analysis["metrics"] is None


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('{"max_error_ratio": 0.04}', "lacks max_p95_ms, min_requests, synthetic_rps"),
        ("[1, 2]", "expected a JSON object"),
        ("{oops", "invalid JSON"),
    ],
)
def test_analyze_rejects_bad_rollout_files(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    content: str,
    message: str,
) -> None:
    rollout = tmp_path / "rollout.json"
    rollout.write_text(content, encoding="utf-8")
    argv = [
        "analyze",
        "--env",
        "production",
        "--revision",
        "svc-002",
        "--url",
        "u",
        "--rollout",
        str(rollout),
    ]
    assert run(capsys, *argv)[0] == 1
    assert message in caplog.text


# --------------------------------------------------------------------------- smoke, token, serve-mcp


def test_smoke_passes_and_fails(
    capsys: pytest.CaptureFixture[str],
    http_handler: Callable[..., list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen = http_handler(lambda request: httpx.Response(200))
    code, report = run(capsys, "smoke", "--url", "https://svc.run.app")
    assert code == 0
    assert report["ok"] is True
    assert seen == ["/health", "/version"]

    http_handler(lambda request: httpx.Response(503 if request.url.path == "/version" else 200))
    code, report = run(
        capsys,
        "smoke",
        "--url",
        "https://svc.run.app",
        "--paths",
        "/health,/version",
        "--attempts",
        "2",
        "--retry-delay",
        "0",
    )
    assert code == 1
    assert [check["ok"] for check in report["checks"]] == [True, False]
    assert "https://svc.run.app/version answered 503" in caplog.text


def test_token(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    def access_token(*, dry_run: bool = False) -> str | None:
        calls.append(dry_run)
        return None if dry_run else "ya29.token"

    monkeypatch.setattr(gcp, "access_token", access_token)
    assert run(capsys, "token") == (0, "ya29.token\n")
    assert run(capsys, "--dry-run", "token") == (0, "")
    assert calls == [False, True]


def test_serve_mcp_builds_settings_from_flags_and_env(
    monkeypatch: pytest.MonkeyPatch, config_path: str, policy_path: str
) -> None:
    served: list[mcp_server.OpsSettings] = []
    monkeypatch.setattr(mcp_server, "serve", served.append)
    monkeypatch.setenv("PORT", "9000")
    monkeypatch.setenv("RISKGATE_MCP_ALLOWED_HOSTS", "ops.example.run.app")
    assert cli.main(["--dry-run", "--config", config_path, "--policy", policy_path, "serve-mcp"]) == 0
    (settings,) = served
    assert (settings.port, settings.dry_run, settings.policy_path, settings.config_path) == (
        9000,
        True,
        policy_path,
        config_path,
    )
    assert "ops.example.run.app" in settings.allowed_hosts


def test_serve_mcp_rejects_bad_keys(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, config_path: str
) -> None:
    monkeypatch.setattr(mcp_server, "serve", lambda settings: pytest.fail("must not serve"))
    monkeypatch.setenv("RISKGATE_OPS_KEYS", "alice:reader:short")
    assert cli.main(["--config", config_path, "serve-mcp"]) == 1
    assert "at least 32 characters" in caplog.text
