from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from riskgate.cli import main
from riskgate.policy import Policy, load_policy

from .helpers import GITLAB, LEDGER, PROJECT_ID, PROJECT_URL


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry backoff in the HTTP clients must not slow the tests down."""
    monkeypatch.setattr(time, "sleep", lambda seconds: None)


@pytest.fixture
def policy_path(repo_root: Path) -> Path:
    return repo_root / ".riskgate" / "policy.yml"


@pytest.fixture
def policy(policy_path: Path) -> Policy:
    return load_policy(policy_path)


@pytest.fixture
def ci_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A main-branch CI job with a PAT, a job token and the Ledger configured."""
    for key, value in {
        "CI_SERVER_URL": GITLAB,
        "CI_PROJECT_ID": PROJECT_ID,
        "CI_PROJECT_URL": PROJECT_URL,
        "CI_DEFAULT_BRANCH": "main",
        "CI_PIPELINE_ID": "901",
        "CI_PIPELINE_URL": f"{PROJECT_URL}/-/pipelines/901",
        "CI_JOB_TOKEN": "job-token",
        "RISKGATE_GITLAB_TOKEN": "pat-token",
        "RISKGATE_LEDGER_URL": LEDGER,
        "RISKGATE_ID_TOKEN": "id-token",
    }.items():
        monkeypatch.setenv(key, value)


@pytest.fixture
def run_cli(policy_path: Path, tmp_path: Path) -> Callable[..., int]:
    """``riskgate`` with the shipped policy and a config file that does not exist (defaults)."""

    def run(*argv: str) -> int:
        return main(["--policy", str(policy_path), "--config", str(tmp_path / "no-config.yml"), *argv])

    return run
