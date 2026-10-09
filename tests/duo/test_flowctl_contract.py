"""The riskgate-flow contract (SPEC 6.5): one route token, no newline, exit 0, and routers that match it."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from riskgate import flowctl

from .conftest import Flow
from .fakes import FakeGitLab

ROUTE_PREFIX = "Exit code: 0\n"
FLOW_FILES = ("flows/riskgate-delivery.yml", "flows/riskgate-incident.yml")


def flowctl_steps(definition: dict[str, Any]) -> list[tuple[dict, list[str]]]:
    """(component, argv after ``python3 -m riskgate.flowctl``) for every flowctl run_command step."""
    steps = []
    for component in definition["components"]:
        if component.get("tool_name") != "run_command":
            continue
        command = next(item["from"] for item in component["inputs"] if item["as"] == "command")
        words = [word for word in shlex.split(command) if not word.startswith("2>")]
        if words[:3] == ["python3", "-m", "riskgate.flowctl"]:
            steps.append((component, words[3:]))
    return steps


@pytest.mark.parametrize("command", sorted(flowctl.COMMANDS))
def test_every_command_prints_one_known_token_without_a_newline(flow: Flow, command: str) -> None:
    token = flow(command)

    assert token in (*flowctl.TOKENS[command], flowctl.ERROR)
    assert "\n" not in token and token.strip() == token


def test_tokens_table_covers_every_command() -> None:
    assert set(flowctl.TOKENS) == set(flowctl.COMMANDS)


@pytest.mark.parametrize("argv", [["no-such-command"], [], ["wait-pipeline", "--max-seconds", "soon"]])
def test_bad_arguments_print_error(flow: Flow, argv: list[str]) -> None:
    assert flow(*argv) == "error"


def test_escalate_rejects_unknown_reasons(flow: Flow) -> None:
    assert flow("escalate", "--reason", "bored") == "error"


def test_an_unexpected_failure_prints_error_and_records_the_blocker(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.failing.add("get_issue")
    flow.write("goal.txt", "7")

    assert flow("init") == "error"
    assert flow.state()["blocker"].startswith("Step init failed unexpectedly: FakeGitLabError")
    assert "riskgate-flow init failed" in flow.log and "Traceback" in flow.log


def test_a_blocker_that_cannot_be_recorded_is_logged(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.failing.add("get_issue")
    flow.write("goal.txt", "7")
    flow.write("state.json", "[]")

    assert flow("init") == "error"
    assert "could not record the failure in state.json" in flow.log


def test_help_prints_usage_and_no_token(flow: Flow, capsys: pytest.CaptureFixture[str]) -> None:
    assert flow("--help").startswith("usage: riskgate-flow")


def test_commands_without_api_calls_never_build_a_client(flow: Flow) -> None:
    def no_client() -> Any:
        raise AssertionError("the GitLab client must not be created")

    flow.set_state(issue_iid=7)
    flow.write(
        "plan.json",
        {"issue_iid": 7, "summary": "s", "files": ["src/a.py"], "risk": "low", "tests": [], "acceptance": []},
    )

    assert flow("plan-gate", client_factory=no_client) == "proceed"
    assert flow("fix-attempt", client_factory=no_client) == "retry"
    assert flow("remediation-route", client_factory=no_client) == "none"


def test_the_project_falls_back_to_the_duo_workflow_variable(
    flow: Flow, gitlab: FakeGitLab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CI_PROJECT_ID")
    monkeypatch.setenv("DUO_WORKFLOW_PROJECT_ID", "42")
    gitlab.add_issue(7, labels=["riskgate"])
    flow.write("goal.txt", "7")

    assert flow("init") == "go"


def test_a_missing_project_is_an_error(flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI_PROJECT_ID")
    flow.write("goal.txt", "7")

    assert flow("init") == "error"
    assert "neither CI_PROJECT_ID nor DUO_WORKFLOW_PROJECT_ID is set" in flow.log


def test_details_are_appended_to_the_run_log(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_issue(7, labels=["riskgate"])
    flow.write("goal.txt", "7")

    flow("init")
    flow("fix-attempt")

    assert "riskgate-flow init -> go" in flow.log
    assert "riskgate-flow fix-attempt -> retry" in flow.log


def test_the_module_entry_point_used_by_the_flows(repo_root: Path) -> None:
    """``python3 -m riskgate.flowctl`` runs the module as __main__; its logs must still reach log.txt."""
    env = {**os.environ, "PYTHONPATH": str(repo_root / "src")}
    command = [sys.executable, "-m", "riskgate.flowctl", "fix-attempt"]
    # A short directory of its own: Windows cannot start a process whose cwd is longer than MAX_PATH.
    with tempfile.TemporaryDirectory(prefix="rgflow-") as checkout:
        root = Path(checkout)
        (root / ".riskgate" / "run").mkdir(parents=True)
        shutil.copy(repo_root / ".riskgate" / "policy.yml", root / ".riskgate" / "policy.yml")

        result = subprocess.run(command, cwd=root, env=env, capture_output=True, check=False, timeout=60)
        log_text = (root / ".riskgate" / "run" / "log.txt").read_text(encoding="utf-8")

    assert (result.returncode, result.stdout) == (0, b"retry")
    assert "INFO riskgate.flowctl: riskgate-flow fix-attempt -> retry" in log_text


def test_init_through_the_real_gitlab_client(flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("riskgate.gitlab")
    respx = pytest.importorskip("respx")
    monkeypatch.setenv("GITLAB_TOKEN", "flow-oauth-token")
    monkeypatch.setenv("GITLAB_BASE_URL", "https://gitlab.example")
    flow.write("goal.txt", "Input: ship it\nContext: {Issue IID: 7}")

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://gitlab.example/api/v4/projects/42/issues/7").respond(
            json={"iid": 7, "title": "Add a version endpoint", "labels": ["riskgate"], "web_url": "u"}
        )
        assert flow("init", client_factory=flowctl.flow_client) == "go"

    assert route.calls.last.request.headers["Authorization"] == "Bearer flow-oauth-token"


def test_the_default_client_comes_from_the_flow_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    created = []

    class FakeClient:
        @classmethod
        def from_flow_env(cls) -> FakeClient:
            created.append(cls)
            return cls()

    fake_module = types.ModuleType("riskgate.gitlab")
    fake_module.GitLabClient = FakeClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "riskgate.gitlab", fake_module)

    assert isinstance(flowctl.flow_client(), FakeClient)
    assert created == [FakeClient]


@pytest.mark.parametrize("flow_file", FLOW_FILES)
def test_flow_routers_only_use_tokens_their_command_prints(repo_root: Path, flow_file: str) -> None:
    definition = yaml.safe_load((repo_root / flow_file).read_text(encoding="utf-8"))["definition"]
    routers = {router["from"]: router for router in definition["routers"]}
    steps = flowctl_steps(definition)
    assert steps, f"{flow_file} has no flowctl steps"
    for component, argv in steps:
        name = component["name"]
        args = flowctl.build_parser().parse_args(argv)  # the flow's arguments are valid
        router = routers[name]
        if "condition" not in router:
            continue
        condition = router["condition"]
        assert condition["input"] == f"context:{name}.tool_responses"
        keys = [key for key in condition["routes"] if key != "default_route"]
        assert all(key.startswith(ROUTE_PREFIX) for key in keys), name
        tokens = {key.removeprefix(ROUTE_PREFIX) for key in keys}
        assert tokens <= set(flowctl.TOKENS[args.command]), (
            f"{name}: {tokens - set(flowctl.TOKENS[args.command])}"
        )


@pytest.mark.parametrize("flow_file", FLOW_FILES)
def test_flowctl_steps_keep_stdout_clean(repo_root: Path, flow_file: str) -> None:
    definition = yaml.safe_load((repo_root / flow_file).read_text(encoding="utf-8"))["definition"]
    for component in definition["components"]:
        if component.get("tool_name") != "run_command":
            continue
        command = component["inputs"][0]["from"]
        if "riskgate.flowctl" in command:
            assert command.endswith(" 2>>.riskgate/run/stderr.log"), component["name"]
        else:
            assert command.endswith("printf ready"), component["name"]


def test_delivery_flow_routes_every_wait_outcome(repo_root: Path) -> None:
    definition = yaml.safe_load((repo_root / FLOW_FILES[0]).read_text(encoding="utf-8"))["definition"]
    routes = next(r for r in definition["routers"] if r["from"] == "wait_pipeline")["condition"]["routes"]
    expected = {
        "passed": "handoff",
        "failed": "fix_budget",
        "running": "wait_pipeline",
        "none": "wait_pipeline",
        "timeout": "escalate",
        "canceled": "escalate",
    }
    assert {
        key.removeprefix(ROUTE_PREFIX): target for key, target in routes.items() if key != "default_route"
    } == expected
    assert routes["default_route"] == "escalate"
