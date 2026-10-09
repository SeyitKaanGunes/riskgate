from __future__ import annotations

import json
import sys
import types
from collections.abc import Callable

import pytest

from riskgate import flowctl

from .conftest import Flow
from .fakes import WEB, FakeGitLab

OPS_URL = "https://riskgate-ops-123.us-central1.run.app"
REVISION = "riskgate-ledger-00042-abc"


def incident_goal(**overrides: object) -> str:
    goal = {
        "kind": "riskgate-incident",
        "incident_iid": 30,
        "mr_iid": 12,
        "revision": REVISION,
        "environment": "production",
        "reason": "canary error ratio 0.12 > 0.03",
    }
    goal.update(overrides)
    return json.dumps(goal)


@pytest.fixture
def ops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RISKGATE_OPS_URL", OPS_URL)
    monkeypatch.setenv("RISKGATE_ID_TOKEN", "gitlab-id-token")


# --------------------------------------------------------------------------- incident-init


@pytest.mark.usefixtures("ops")
def test_incident_init_from_the_api_goal(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.mcp_results = {
        "get_service_health": {"status": "degraded", "error_ratio": 0.12},
        "list_revisions": {"revisions": [{"name": REVISION}]},
    }
    flow.write("goal.txt", incident_goal())

    assert flow("incident-init") == "ok"
    assert flow.read("incident.json") == {
        "incident_iid": 30,
        "mr_iid": 12,
        "revision": REVISION,
        "environment": "production",
        "reason": "canary error ratio 0.12 > 0.03",
        "health": {"status": "degraded", "error_ratio": 0.12},
        "revisions": [{"name": REVISION}],
    }
    endpoint = f"{OPS_URL}/mcp"
    assert flow.mcp_calls == [
        (
            endpoint,
            "gitlab-id-token",
            "get_service_health",
            {"environment": "production", "minutes": 10, "revision": REVISION},
        ),
        (endpoint, "gitlab-id-token", "list_revisions", {"environment": "production"}),
    ]
    assert gitlab.calls == []
    assert flow.state() == {"incident_iid": 30, "mr_iid": 12}


def test_incident_init_from_a_mention_reads_the_incident_issue(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_issue(
        30,
        labels=["riskgate-incident", "riskgate"],
        issue_type="incident",
        title="Production canary of !12 rolled back",
        description=f"The canary of !12 breached its error budget.\n\n**Revision:** `{REVISION}`",
    )
    flow.write("goal.txt", "Input: @ai-riskgate-incident investigate\nContext: {Issue IID: 30}")

    assert flow("incident-init") == "ok"
    incident = flow.read("incident.json")
    assert (incident["incident_iid"], incident["mr_iid"], incident["revision"]) == (30, 12, REVISION)
    assert incident["reason"] == "Production canary of !12 rolled back"
    assert (incident["environment"], incident["health"], incident["revisions"]) == ("production", None, None)
    assert flow.mcp_calls == []  # no ops URL configured


def test_incident_init_completes_a_partial_goal_from_the_evidence_note(
    flow: Flow, gitlab: FakeGitLab
) -> None:
    gitlab.add_issue(30, description="See the evidence below.")
    gitlab.issue_notes[30].append(
        {"id": 1, "body": f"{flowctl.INCIDENT_MARKER}\nRollback of !15, revision: {REVISION}"}
    )
    gitlab.issue_notes[30].append({"id": 2, "body": "Unrelated !99"})
    flow.write("goal.txt", incident_goal(mr_iid=None, revision=None))

    assert flow("incident-init") == "ok"
    incident = flow.read("incident.json")
    assert (incident["mr_iid"], incident["revision"]) == (15, REVISION)
    assert incident["reason"] == "canary error ratio 0.12 > 0.03"


def test_incident_init_reads_the_ops_url_from_the_config_file(flow: Flow) -> None:
    (flow.root / ".riskgate" / "config.yml").write_text(f"version: 1\nurls:\n  ops: {OPS_URL}/mcp/\n")
    flow.write("goal.txt", incident_goal())

    assert flow("incident-init") == "ok"
    assert {call[0] for call in flow.mcp_calls} == {f"{OPS_URL}/mcp"}
    assert {call[1] for call in flow.mcp_calls} == {None}


@pytest.mark.usefixtures("ops")
def test_incident_init_survives_an_unreachable_ops_server(flow: Flow) -> None:
    flow.mcp_results = {"get_service_health": ConnectionError("refused"), "list_revisions": TimeoutError()}
    flow.write("goal.txt", incident_goal())

    assert flow("incident-init") == "ok"
    incident = flow.read("incident.json")
    assert (incident["health"], incident["revisions"]) == (None, None)
    assert "could not query get_service_health" in flow.log


@pytest.mark.usefixtures("ops")
def test_incident_init_calls_the_riskgate_ops_mcp_client(flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None, str, dict]] = []

    def call_tool(url: str, token: str | None, tool: str, args: dict) -> dict:
        calls.append((url, token, tool, args))
        return {"result": [{"name": REVISION}]} if tool == "list_revisions" else {"status": "healthy"}

    client = types.ModuleType("riskgate.ops.mcp_client")
    client.call_tool = call_tool  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "riskgate.ops", types.ModuleType("riskgate.ops"))
    monkeypatch.setitem(sys.modules, "riskgate.ops.mcp_client", client)
    flow.mcp_call = None
    flow.write("goal.txt", incident_goal())

    assert flow("incident-init") == "ok"
    assert [call[2] for call in calls] == ["get_service_health", "list_revisions"]
    incident = flow.read("incident.json")
    assert (incident["health"], incident["revisions"]) == ({"status": "healthy"}, [{"name": REVISION}])


@pytest.mark.usefixtures("ops")
def test_incident_init_without_the_mcp_client(flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "riskgate.ops.mcp_client", None)  # makes the import fail
    flow.mcp_call = None
    flow.write("goal.txt", incident_goal())

    assert flow("incident-init") == "ok"
    assert flow.read("incident.json")["health"] is None
    assert "the MCP client is unavailable" in flow.log


def test_incident_init_with_an_invalid_config_file(flow: Flow) -> None:
    (flow.root / ".riskgate" / "config.yml").write_text("version: 2\n", encoding="utf-8")
    flow.write("goal.txt", incident_goal())

    assert flow("incident-init") == "ok"
    assert flow.mcp_calls == []
    assert "cannot read .riskgate/config.yml" in flow.log


@pytest.mark.parametrize(
    "goal", ["hello", "", '{"kind": "other"}', incident_goal(incident_iid=None, mr_iid=None)]
)
def test_incident_init_without_context(flow: Flow, goal: str) -> None:
    flow.write("goal.txt", goal)

    assert flow("incident-init") == "no_context"
    assert not flow.exists("incident.json")


# --------------------------------------------------------------------------- remediation-route


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ({"action": "revert", "reason": "the canary failed"}, "revert"),
        ({"action": "none", "reason": "not merged"}, "none"),
        ({"action": "rollback"}, "none"),
        ('```json\n{"action": "revert"}\n```', "revert"),
        ("{broken", "none"),
        (None, "none"),
    ],
)
def test_remediation_route(flow: Flow, content: object, expected: str) -> None:
    if content is not None:
        flow.write("remediation.json", content)

    assert flow("remediation-route") == expected


# --------------------------------------------------------------------------- revert


@pytest.mark.parametrize(
    ("before", "current", "expected"),
    [
        ("v1", "v2", {"action": "update", "file_path": "a.py", "content": "v1"}),
        ("v1", None, {"action": "create", "file_path": "a.py", "content": "v1"}),
        (None, "v2", {"action": "delete", "file_path": "a.py"}),
        ("same", "same", None),
        (None, None, None),
    ],
)
def test_restore_action(before: str | None, current: str | None, expected: dict | None) -> None:
    assert flowctl.restore_action("a.py", before, current) == expected


def merged_mr(gitlab: FakeGitLab, **extra: object) -> None:
    fields = {"state": "merged", "merge_commit_sha": "m3rge", **extra}
    gitlab.add_mr(12, title="Add a cache", description="Closes #7", **fields)
    gitlab.commits["m3rge"] = {"id": "m3rge", "parent_ids": ["par3nt", "feature-tip"]}
    gitlab.commits["squ4sh"] = {"id": "squ4sh", "parent_ids": ["par3nt"]}
    gitlab.changes[12] = [
        {"old_path": "src/app.py", "new_path": "src/app.py"},
        {"old_path": "src/cache.py", "new_path": "src/cache.py", "new_file": True},
        {"old_path": "src/legacy.py", "new_path": "src/legacy.py", "deleted_file": True},
        {"old_path": "src/old_name.py", "new_path": "src/new_name.py", "renamed_file": True},
        {"old_path": "README.md", "new_path": "README.md"},
    ]
    gitlab.files.update(
        {
            ("par3nt", "src/app.py"): "v1\n",
            ("par3nt", "src/legacy.py"): "legacy\n",
            ("par3nt", "src/old_name.py"): "moved\n",
            ("par3nt", "README.md"): "readme\n",
            ("main", "src/app.py"): "v2\n",
            ("main", "src/cache.py"): "cache\n",
            ("main", "src/new_name.py"): "moved\n",
            ("main", "README.md"): "readme\n",
        }
    )


def test_revert_restores_every_touched_file_to_its_pre_merge_content(flow: Flow, gitlab: FakeGitLab) -> None:
    merged_mr(gitlab)
    flow.write("incident.json", {"incident_iid": 30, "mr_iid": 12})
    flow.set_state(incident_iid=30, mr_iid=12)

    assert flow("revert") == "opened"
    assert gitlab.branches == {"riskgate/revert-12": "main"}
    [commit] = gitlab.created_commits
    assert commit["branch"] == "riskgate/revert-12"
    assert commit["actions"] == [
        {"action": "update", "file_path": "src/app.py", "content": "v1\n"},
        {"action": "delete", "file_path": "src/cache.py"},
        {"action": "create", "file_path": "src/legacy.py", "content": "legacy\n"},
        {"action": "delete", "file_path": "src/new_name.py"},
        {"action": "create", "file_path": "src/old_name.py", "content": "moved\n"},
    ]
    assert commit["message"].startswith('Revert "Add a cache"\n')
    assert commit["message"].rstrip().endswith("RiskGate-Revert-Of: !12")
    revert = gitlab.mrs[100]
    assert revert["title"] == 'Revert "Add a cache"'
    assert revert["description"].startswith("RiskGate-Revert-Of: !12\n\nRelates to #30\n")
    assert "Closes" not in revert["description"]
    assert revert["labels"] == ["riskgate", "riskgate-revert"]
    assert (revert["source_branch"], revert["target_branch"]) == ("riskgate/revert-12", "main")
    state = flow.state()
    assert (state["revert_mr_iid"], state["revert_mr_url"]) == (100, f"{WEB}/-/merge_requests/100")


def test_revert_uses_the_squash_commit_and_the_default_branch(
    flow: Flow, gitlab: FakeGitLab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_DEFAULT_BRANCH", "trunk")
    merged_mr(gitlab, merge_commit_sha=None, squash_commit_sha="squ4sh")
    gitlab.files[("trunk", "src/app.py")] = "v2\n"
    flow.write("incident.json", {"incident_iid": None, "mr_iid": 12})

    assert flow("revert") == "opened"
    assert gitlab.branches == {"riskgate/revert-12": "trunk"}
    assert gitlab.mrs[100]["target_branch"] == "trunk"
    assert "Relates to" not in gitlab.mrs[100]["description"]


def test_revert_reuses_an_open_revert_merge_request(flow: Flow, gitlab: FakeGitLab) -> None:
    merged_mr(gitlab)
    gitlab.add_mr(40, source_branch="riskgate/revert-12", labels=["riskgate", "riskgate-revert"])
    flow.write("incident.json", {"incident_iid": 30, "mr_iid": 12})

    assert flow("revert") == "opened"
    assert flow.state()["revert_mr_iid"] == 40
    assert gitlab.created_commits == [] and gitlab.branches == {}


@pytest.mark.parametrize(
    ("setup", "incident", "reason"),
    [
        (lambda g: merged_mr(g, state="opened"), {"mr_iid": 12}, "!12 is not merged (state opened)"),
        (lambda g: merged_mr(g, merge_commit_sha=None), {"mr_iid": 12}, "!12 has no merge or squash commit"),
        (lambda g: None, {"incident_iid": 30}, "the incident does not name the merge request to revert"),
    ],
)
def test_revert_fails_without_a_revertable_merge(
    flow: Flow, gitlab: FakeGitLab, setup: Callable[[FakeGitLab], None], incident: dict, reason: str
) -> None:
    setup(gitlab)
    flow.write("incident.json", incident)

    assert flow("revert") == "failed"
    assert flow.state()["revert_error"] == reason
    assert gitlab.created_commits == []


def test_revert_fails_when_main_already_matches(flow: Flow, gitlab: FakeGitLab) -> None:
    merged_mr(gitlab)
    gitlab.changes[12] = [{"old_path": "README.md", "new_path": "README.md"}]
    flow.write("incident.json", {"mr_iid": 12})

    assert flow("revert") == "failed"
    assert flow.state()["revert_error"] == "main already matches the content before !12"
    assert gitlab.branches == {}


def test_revert_reports_api_errors(flow: Flow, gitlab: FakeGitLab) -> None:
    merged_mr(gitlab)
    gitlab.branches["riskgate/revert-12"] = "main"  # left over from an earlier run without an MR
    flow.write("incident.json", {"mr_iid": 12})

    assert flow("revert") == "error"
    assert "Branch already exists" in flow.state()["blocker"]


def test_the_revert_merge_request_passes_the_gates_revert_verification(
    flow: Flow, gitlab: FakeGitLab
) -> None:
    """The closed loop: the gate (riskgate.cli.verify_revert, SPEC 5.2) fast-tracks what flowctl opens."""
    cli = pytest.importorskip("riskgate.cli")
    merged_mr(gitlab)
    gitlab.changes[12] = [change for change in gitlab.changes[12] if change["new_path"] != "README.md"]
    gitlab.add_issue(
        30, labels=["riskgate-incident", "riskgate"], description="RiskGate rolled back the canary of !12."
    )
    flow.write("incident.json", {"incident_iid": 30, "mr_iid": 12})

    assert flow("revert") == "opened"
    verified, reason = cli.verify_revert(gitlab, "42", gitlab.get_mr("42", 100))
    assert verified, reason

    gitlab.files[("riskgate/revert-12", "src/app.py")] = "v1 with a sneaky edit\n"
    verified, reason = cli.verify_revert(gitlab, "42", gitlab.get_mr("42", 100))
    assert not verified and "src/app.py" in reason


def test_revert_needs_the_parent_of_the_merge_commit(flow: Flow, gitlab: FakeGitLab) -> None:
    merged_mr(gitlab)
    gitlab.commits["m3rge"]["parent_ids"] = []
    flow.write("incident.json", {"mr_iid": 12})

    assert flow("revert") == "error"
    assert "commit m3rge has no parent" in flow.state()["blocker"]


# --------------------------------------------------------------------------- incident-close


def test_incident_close_summarizes_the_revert(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, state="merged", description="Closes #7\n\nAdds a cache.")
    flow.write(
        "incident.json",
        {
            "incident_iid": 30,
            "mr_iid": 12,
            "revision": REVISION,
            "environment": "production",
            "reason": "canary failed",
            "health": {"status": "degraded", "error_ratio": 0.12, "series": [1, 2]},
            "revisions": None,
        },
    )
    flow.write("remediation.json", {"action": "revert", "reason": "The cache breaks /api/stats."})
    flow.set_state(incident_iid=30, mr_iid=12, revert_mr_iid=100, revert_mr_url=f"{WEB}/-/merge_requests/100")

    assert flow("incident-close") == "done"
    [summary] = gitlab.issue_notes[30]
    body = summary["body"]
    assert body.startswith(flowctl.INCIDENT_SUMMARY_MARKER)
    assert "**Remediation:** revert: The cache breaks /api/stats." in body
    assert f"[!100]({WEB}/-/merge_requests/100)" in body
    assert f"merge request !12 · revision `{REVISION}` · environment production" in body
    assert "status degraded, error_ratio 0.12" in body
    [original] = gitlab.issue_notes[7]
    assert "Incident: #30." in original["body"] and "!100" in original["body"]


def test_incident_close_reports_a_failed_revert(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.write("incident.json", {"incident_iid": 30, "mr_iid": 12})
    flow.write("remediation.json", {"action": "revert", "reason": "bad change"})
    flow.set_state(revert_error="!12 is not merged (state opened)")

    assert flow("incident-close") == "done"
    body = gitlab.issue_notes[30][0]["body"]
    assert "**Revert failed:** !12 is not merged (state opened). A human must revert !12." in body
    assert "not available" in body


def test_incident_close_without_a_revert_and_upserts_its_note(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.write("incident.json", {"incident_iid": 30, "mr_iid": None})
    flow.write("remediation.json", {"action": "none", "reason": "No merge request is linked."})

    assert flow("incident-close") == "done"
    assert flow("incident-close") == "done"
    [summary] = gitlab.issue_notes[30]
    assert "**Remediation:** none: No merge request is linked." in summary["body"]
    assert "Revert" not in summary["body"]


def test_incident_close_never_fails(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.failing.update({"upsert_issue_note", "get_mr"})
    flow.write("incident.json", {"incident_iid": 30, "mr_iid": 12})

    assert flow("incident-close") == "done"


def test_incident_close_tolerates_corrupt_run_files(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, state="merged", description="Fixes #7")
    flow.write("incident.json", {"incident_iid": 30, "mr_iid": 12})
    flow.write("remediation.json", "{broken")
    flow.write("state.json", "[1, 2]")

    assert flow("incident-close") == "done"
    assert "**Remediation:** none: no reason recorded" in gitlab.issue_notes[30][0]["body"]
    assert "No revert merge request was opened" in gitlab.issue_notes[7][0]["body"]
