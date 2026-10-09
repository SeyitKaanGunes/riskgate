from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests hermetic: no real tokens or GitLab CI variables leak in from the host."""
    for key in list(os.environ):
        if key.startswith(("RISKGATE_", "CI_", "GITLAB_", "DUO_WORKFLOW_", "GOOGLE_", "K_")):
            monkeypatch.delenv(key, raising=False)
