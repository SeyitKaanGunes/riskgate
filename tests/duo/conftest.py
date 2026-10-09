from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from riskgate import flowctl

from .fakes import PROJECT, FakeGitLab


class FakeClock:
    """Wall clock and sleep for wait-pipeline; ``on_sleep`` lets a test change GitLab state between polls."""

    def __init__(self, start: float = 1_760_000_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []
        self.on_sleep: Callable[[], None] | None = None

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep()


class Flow:
    """Runs ``riskgate-flow`` commands in a temporary checkout against a fake GitLab and MCP server."""

    def __init__(self, root: Path, gitlab: FakeGitLab, capsys: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.run_dir = root / ".riskgate" / "run"
        self.gitlab = gitlab
        self.clock = FakeClock()
        self.mcp_results: dict[str, Any] = {}
        self.mcp_calls: list[tuple[str, str | None, str, dict]] = []
        # None makes flowctl import riskgate.ops.mcp_client.call_tool, as in a real flow job.
        self.mcp_call: flowctl.McpCaller | None = self._mcp
        self._capsys = capsys

    def __call__(self, *argv: str, client_factory: Callable[[], Any] | None = None) -> str:
        """Run one command and return exactly what it wrote to stdout."""
        self._capsys.readouterr()
        code = flowctl.main(
            list(argv),
            client_factory=client_factory or (lambda: self.gitlab),
            mcp_call=self.mcp_call,
            sleep=self.clock.sleep,
            clock=self.clock.time,
        )
        assert code == 0
        return self._capsys.readouterr().out

    def _mcp(self, url: str, token: str | None, tool: str, args: dict) -> Any:
        self.mcp_calls.append((url, token, tool, args))
        result = self.mcp_results.get(tool)
        if isinstance(result, Exception):
            raise result
        return result

    def write(self, name: str, content: Any) -> None:
        text = content if isinstance(content, str) else json.dumps(content)
        (self.run_dir / name).write_text(text, encoding="utf-8")

    def read(self, name: str) -> Any:
        return json.loads((self.run_dir / name).read_text(encoding="utf-8"))

    def exists(self, name: str) -> bool:
        return (self.run_dir / name).exists()

    def state(self) -> dict[str, Any]:
        return self.read("state.json")

    def set_state(self, **values: Any) -> None:
        self.write("state.json", values)

    @property
    def log(self) -> str:
        return (self.run_dir / "log.txt").read_text(encoding="utf-8")


@pytest.fixture
def gitlab() -> FakeGitLab:
    return FakeGitLab()


@pytest.fixture
def flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    repo_root: Path,
    gitlab: FakeGitLab,
    capsys: pytest.CaptureFixture[str],
) -> Flow:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CI_PROJECT_ID", PROJECT)
    (tmp_path / ".riskgate" / "run").mkdir(parents=True)
    shutil.copy(repo_root / ".riskgate" / "policy.yml", tmp_path / ".riskgate" / "policy.yml")
    return Flow(tmp_path, gitlab, capsys)
