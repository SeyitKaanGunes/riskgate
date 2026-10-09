from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from riskgate.policy import Policy, load_policy, parse_policy

from .helpers import FIXTURES


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def policy(repo_root: Path) -> Policy:
    return load_policy(repo_root / ".riskgate" / "policy.yml")


@pytest.fixture
def policy_raw(policy: Policy) -> dict[str, Any]:
    """A deep copy of the shipped policy document, safe to mutate in a test."""
    return copy.deepcopy(policy.raw)


@pytest.fixture
def make_policy(policy_raw: dict[str, Any]) -> Callable[[Callable[[dict[str, Any]], None]], Policy]:
    """Build a policy from the shipped one with a mutation applied."""

    def build(mutate: Callable[[dict[str, Any]], None]) -> Policy:
        raw = copy.deepcopy(policy_raw)
        mutate(raw)
        return parse_policy(raw)

    return build
