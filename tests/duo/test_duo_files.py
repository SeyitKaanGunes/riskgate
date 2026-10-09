"""Static checks of the Duo configuration files and of the contracts the flow prompts promise."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from riskgate.config import load_config

from .scripts import validator

GUARDED = (".riskgate/", "flows/", "agents/", ".gitlab/", ".gitlab-ci.yml")
WRITE_TOOL_PREFIXES = (
    "create_",
    "update_",
    "post_",
    "submit_",
    "set_",
    "reply_",
    "add_",
    "dismiss_",
    "confirm_",
    "link_",
    "revert_",
    "start_",
    "run_",
    "edit_",
    "mkdir",
    "ascp_create",
)
OPS_TOOLS = {
    "get_service_health",
    "list_revisions",
    "get_traffic",
    "rollback",
    "get_decision",
    "get_area_trust",
    "explain_policy",
}


def load_yaml(repo_root: Path, path: str) -> Any:
    return yaml.safe_load((repo_root / path).read_text(encoding="utf-8"))


def prompts(repo_root: Path, flow: str) -> dict[str, str]:
    definition = load_yaml(repo_root, f"flows/{flow}")["definition"]
    return {item["prompt_id"]: item["prompt_template"]["system"] for item in definition["prompts"]}


@pytest.fixture
def delivery_prompts(repo_root: Path) -> dict[str, str]:
    return prompts(repo_root, "riskgate-delivery.yml")


# --------------------------------------------------------------------------- agent-config.yml


def test_agent_config_uses_only_documented_keys(repo_root: Path) -> None:
    config = load_yaml(repo_root, ".gitlab/duo/agent-config.yml")

    assert set(config) <= {"image", "setup_script", "network_policy", "cache", "id_tokens"}
    assert set(config["network_policy"]) <= {
        "allowed_domains",
        "denied_domains",
        "include_recommended_allowed",
        "allow_all_unix_sockets",
    }
    assert set(config["cache"]) <= {"key", "paths"} and len(config["cache"]["key"]["files"]) <= 10


def test_agent_config_installs_riskgate_and_issues_the_id_token(repo_root: Path) -> None:
    config = load_yaml(repo_root, ".gitlab/duo/agent-config.yml")

    install = config["setup_script"][0]
    assert install.startswith("python3 -m pip install") and install.endswith(" .")
    assert config["id_tokens"] == {
        "RISKGATE_ID_TOKEN": {"aud": load_config(repo_root / ".riskgate/config.yml").oidc.audience}
    }
    domains = config["network_policy"]["allowed_domains"]
    assert {"*.run.app", "pypi.org", "files.pythonhosted.org"} <= set(domains)
    assert "*" not in domains


# --------------------------------------------------------------------------- MCP and code review


def test_mcp_example_configures_the_ops_server(repo_root: Path) -> None:
    config = json.loads((repo_root / ".gitlab/duo/mcp.json.example").read_text(encoding="utf-8"))

    server = config["mcpServers"]["riskgate-ops"]
    assert server["type"] == "http"
    assert server["url"].startswith("https://") and server["url"].endswith("/mcp")
    assert re.fullmatch(r"Bearer <[^>]+>", server["headers"]["Authorization"])
    assert set(server["approvedTools"]) <= OPS_TOOLS - {"rollback"}


def test_mr_review_instructions_format(repo_root: Path) -> None:
    entries = load_yaml(repo_root, ".gitlab/duo/mr-review-instructions.yaml")["instructions"]

    for entry in entries:
        assert set(entry) == {"name", "fileFilters", "instructions"}
        assert entry["name"] and entry["instructions"].strip()
        assert entry["fileFilters"] and all(isinstance(item, str) for item in entry["fileFilters"])
    filters = {item for entry in entries for item in entry["fileFilters"]}
    assert {".riskgate/**", ".gitlab/duo/**", "flows/**", "agents/**", "infra/**"} <= filters


# --------------------------------------------------------------------------- custom agent


def test_explainer_agent_only_reads(repo_root: Path) -> None:
    agent = load_yaml(repo_root, "agents/riskgate-explainer.yml")

    assert agent["public"] is True
    assert set(agent["tools"]) <= validator.GITLAB_TOOLS
    assert not [tool for tool in agent["tools"] if tool.startswith(WRITE_TOOL_PREFIXES)]
    assert "<!-- riskgate:report v1 -->" in agent["system_prompt"]


# --------------------------------------------------------------------------- flow prompts


@pytest.mark.parametrize(
    ("flow", "prompt_id", "run_file", "keys"),
    [
        (
            "riskgate-delivery.yml",
            "riskgate_planner",
            "plan.json",
            ("issue_iid", "summary", "files", "risk", "tests", "acceptance"),
        ),
        ("riskgate-delivery.yml", "riskgate_developer", "mr.json", ("mr_iid", "source_branch")),
        (
            "riskgate-delivery.yml",
            "riskgate_semantic_review",
            "semantic.json",
            (
                "score",
                "level",
                "summary",
                "concerns",
                "area",
                "severity",
                "detail",
                "release_note",
                "change_type",
            ),
        ),
        ("riskgate-delivery.yml", "riskgate_fixer", "fix-<n>.json", ("attempt", "summary", "files")),
        ("riskgate-incident.yml", "riskgate_investigator", "remediation.json", ("action", "reason")),
    ],
)
def test_each_agent_is_told_which_run_file_to_write(
    repo_root: Path, flow: str, prompt_id: str, run_file: str, keys: tuple[str, ...]
) -> None:
    system = " ".join(prompts(repo_root, flow)[prompt_id].split())

    assert f"create_file_with_contents .riskgate/run/{run_file}" in system
    for key in keys:
        assert f'"{key}"' in system, key
    assert "your final answer is" in system and "No further steps are needed" in system


def test_developer_prompt_guards_paths_and_requires_tests(delivery_prompts: dict[str, str]) -> None:
    developer = " ".join(delivery_prompts["riskgate_developer"].split())

    assert (
        "Never touch .riskgate/, flows/, agents/, .gitlab/, .gitlab-ci.yml or ci/ unless plan.json lists that path"
        in developer
    )
    assert "Every code change ships with tests" in developer
    assert "riskgate/<issue_iid>-<slug>" in developer and "Closes #<issue_iid>" in developer
    assert 'labels "riskgate"' in developer
    assert "RiskGate-Fix-Attempt" not in developer


def test_fixer_commits_carry_the_fix_attempt_trailer(delivery_prompts: dict[str, str]) -> None:
    fixer = delivery_prompts["riskgate_fixer"]

    assert (
        "read_file .riskgate/run/state.json: mr_iid, source_branch and fix_attempts. n = fix_attempts."
        in fixer
    )
    assert "RiskGate-Fix-Attempt: <n>" in fixer
    assert all(path in fixer for path in GUARDED)


@pytest.mark.parametrize("flow", ["riskgate-delivery.yml", "riskgate-incident.yml"])
def test_agents_receive_the_project_id(repo_root: Path, flow: str) -> None:
    definition = load_yaml(repo_root, f"flows/{flow}")["definition"]

    for component in definition["components"]:
        if component["type"] == "AgentComponent":
            assert {"from": "context:project_id", "as": "project_id"} in component["inputs"], component[
                "name"
            ]
            assert len(component["toolset"]) <= 8


@pytest.mark.parametrize(
    "path",
    [
        "flows/riskgate-delivery.yml",
        "flows/riskgate-incident.yml",
        "agents/riskgate-explainer.yml",
        ".gitlab/duo/agent-config.yml",
    ],
)
def test_definitions_carry_no_secrets(repo_root: Path, path: str) -> None:
    text = (repo_root / path).read_text(encoding="utf-8")

    assert not re.search(r"glpat-|gloas-|BEGIN [A-Z ]*PRIVATE KEY|Bearer [A-Za-z0-9._-]{20,}", text)


@pytest.mark.parametrize(
    "path",
    [
        "flows/riskgate-delivery.yml",
        "flows/riskgate-incident.yml",
        "agents/riskgate-explainer.yml",
        ".gitlab/duo/agent-config.yml",
        ".gitlab/duo/mr-review-instructions.yaml",
        "scripts/duo/validate_flows.py",
    ],
)
def test_files_use_lf_line_endings(repo_root: Path, path: str) -> None:
    assert b"\r\n" not in (repo_root / path).read_bytes()
