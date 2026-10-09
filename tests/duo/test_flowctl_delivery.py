from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from riskgate import flowctl
from riskgate.report import REPORT_MARKER, to_markdown
from riskgate.scoring import Decision
from riskgate.semantic import SEMANTIC_MARKER, parse_semantic_note

from .conftest import Flow
from .fakes import WEB, FakeGitLab

PLAN = {
    "issue_iid": 7,
    "summary": "Add GET /api/version to the Ledger.",
    "files": ["src/riskgate/ledger/app.py", "tests/ledger/test_version.py"],
    "risk": "low",
    "tests": ["tests/ledger/test_version.py"],
    "acceptance": ["GET /api/version returns the release tag"],
}
SEMANTIC = {
    "score": 0.22,
    "level": "low",
    "summary": "Adds a read-only endpoint.",
    "concerns": [{"area": "src/riskgate/ledger/app.py", "severity": "low", "detail": "New public route."}],
    "release_note": "The Ledger reports its version.",
    "change_type": "feature",
}


def decision_note(autonomy: str = "supervised", score: float = 0.452) -> str:
    decision = Decision.from_dict(
        {
            "schema": "riskgate.decision/v1",
            "score": score,
            "hard_score": 0.4,
            "semantic_score": 0.5,
            "autonomy": autonomy,
            "band_autonomy": autonomy,
            "contributions": [],
            "fired_rules": [],
            "top_drivers": [],
            "missing_inputs": [],
            "areas": ["src/riskgate/ledger"],
            "rollout": {
                "canary_percent": 25,
                "bake_minutes": 8,
                "max_error_ratio": 0.0319,
                "max_p95_ms": 1200,
                "min_requests": 30,
                "synthetic_rps": 2.0,
                "promotion": "manual",
            },
            "policy": {"version": 1, "sha256": "abc"},
        }
    )
    return to_markdown(decision)


# --------------------------------------------------------------------------- goal parsing


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("12", 12),
        (" 12\n", 12),
        ("0", None),
        ("", None),
        ("please fix the login", None),
        ("Input: @ai-riskgate ship it, see #99\nContext: {Issue IID: 7}", 7),
        ("Input: go\nContext: {Work Item IID: 9}", 9),
        ("Input: review\nContext: {MergeRequest IID: 4}", None),
        ("Input: see https://gitlab.example/g/p/-/issues/3\nContext: {MergeRequest IID: 4}", None),
        ('{"issue_iid": 4}', 4),
        ('{"iid": "8"}', 8),
        ('{"object_kind": "work_item", "object_attributes": {"iid": 3}}', 3),
        ('{"kind": "riskgate-incident", "incident_iid": 5}', None),
        ('{"url": "https://gitlab.example/g/p/-/issues/6"}', 6),
        ("https://gitlab.example/g/p/-/issues/21", 21),
        ("https://gitlab.example/g/p/-/work_items/22#note_5", 22),
        ("https://gitlab.example/g/p/-/merge_requests/23", None),
    ],
)
def test_parse_issue_iid(goal: str, expected: int | None) -> None:
    assert flowctl.parse_issue_iid(goal) == expected


# --------------------------------------------------------------------------- init


def test_init_goes_for_a_labelled_issue(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_issue(7, labels=["riskgate"])
    flow.write("goal.txt", "7")

    assert flow("init") == "go"
    assert flow.state() == {
        "issue_iid": 7,
        "issue_title": "Add a version endpoint",
        "issue_url": f"{WEB}/-/issues/7",
        "fix_attempts": 0,
        "wait_started_at": None,
        "mr_iid": None,
    }


def test_init_goes_when_the_flow_is_mentioned_on_an_unlabelled_issue(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_issue(7)
    flow.write("goal.txt", "Input: @ai-riskgate-delivery please ship this\nContext: {Issue IID: 7}")

    assert flow("init") == "go"


def test_init_skips_an_unlabelled_issue(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_issue(7, labels=["bug"])
    flow.write("goal.txt", "7")

    assert flow("init") == "skip"


@pytest.mark.parametrize(
    ("labels", "issue_type"), [(["riskgate", "riskgate-incident"], "issue"), (["riskgate"], "incident")]
)
def test_init_leaves_incidents_to_the_incident_flow(
    flow: Flow, gitlab: FakeGitLab, labels: list[str], issue_type: str
) -> None:
    gitlab.add_issue(30, labels=labels, issue_type=issue_type)
    flow.write("goal.txt", "Input: hi\nContext: {Issue IID: 30}")

    assert flow("init") == "skip"


@pytest.mark.parametrize("resource_file", ["resource_url.txt", "work_item_url.txt"])
def test_init_falls_back_to_the_resource_context(flow: Flow, gitlab: FakeGitLab, resource_file: str) -> None:
    gitlab.add_issue(5, labels=["riskgate"])
    flow.write("goal.txt", "")
    flow.write(resource_file, f"{WEB}/-/work_items/5")

    assert flow("init") == "go"
    assert flow.state()["issue_iid"] == 5


def test_init_skips_a_merge_request_mention_without_calling_gitlab(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.write("goal.txt", "Input: look at /-/issues/3\nContext: {MergeRequest IID: 4}")
    flow.write("resource_url.txt", f"{WEB}/-/merge_requests/4")

    assert flow("init") == "skip"
    assert gitlab.calls == []


def test_init_prints_error_when_the_issue_cannot_be_fetched(flow: Flow) -> None:
    flow.write("goal.txt", "99")

    assert flow("init") == "error"


# --------------------------------------------------------------------------- plan-gate


def test_plan_gate_proceeds_with_a_valid_low_risk_plan(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.set_state(issue_iid=7)
    flow.write("plan.json", PLAN)

    assert flow("plan-gate") == "proceed"
    assert gitlab.calls == []


def test_plan_gate_accepts_a_plan_wrapped_in_a_code_fence(flow: Flow) -> None:
    flow.set_state(issue_iid=7)
    flow.write("plan.json", "```json\n" + json.dumps(PLAN) + "\n```\n")

    assert flow("plan-gate") == "proceed"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"risk": "high"}, "rated the risk high"),
        ({"files": [".gitlab-ci.yml"]}, "guarded paths: .gitlab-ci.yml"),
        ({"files": ["./infra/terraform/main.tf"]}, "guarded paths: ./infra/terraform/main.tf"),
        ({"files": ["flows/riskgate-delivery.yml"]}, "guarded paths"),
        ({"issue_iid": 8}, "the plan is for #8, not #7"),
        ({"risk": "extreme"}, "risk must be one of"),
        ({"files": []}, "lists no files"),
        ({"summary": ""}, "non-empty summary"),
    ],
)
def test_plan_gate_asks_a_human(flow: Flow, gitlab: FakeGitLab, change: dict, reason: str) -> None:
    gitlab.add_issue(7, labels=["riskgate"])
    flow.set_state(issue_iid=7)
    flow.write("plan.json", {**PLAN, **change})

    assert flow("plan-gate") == "approve"
    assert any(reason in item for item in flow.state()["plan_approval_reasons"])
    [note] = gitlab.issue_notes[7]
    assert note["body"].startswith("### RiskGate plan needs approval")
    assert reason in note["body"]


@pytest.mark.parametrize("content", [None, "{not json", "[1, 2]"])
def test_plan_gate_asks_a_human_for_a_missing_or_broken_plan(flow: Flow, content: str | None) -> None:
    flow.set_state(issue_iid=7)
    if content is not None:
        flow.write("plan.json", content)

    assert flow("plan-gate") == "approve"
    assert flow.state()["plan_approval_reasons"][0].startswith("the plan is unusable")


def test_plan_gate_asks_a_human_when_the_policy_is_unreadable(flow: Flow) -> None:
    (flow.root / ".riskgate" / "policy.yml").unlink()
    flow.set_state(issue_iid=7)
    flow.write("plan.json", PLAN)

    assert flow("plan-gate") == "approve"
    assert "policy cannot be loaded" in flow.state()["plan_approval_reasons"][0]


def test_plan_gate_still_routes_when_the_note_cannot_be_posted(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.failing.add("create_issue_note")
    flow.set_state(issue_iid=7)
    flow.write("plan.json", {**PLAN, "risk": "high"})

    assert flow("plan-gate") == "approve"
    assert "could not post the plan-approval note" in flow.log


# --------------------------------------------------------------------------- find-mr


def test_find_mr_uses_mr_json(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, source_branch="riskgate/7-version-endpoint")
    flow.set_state(issue_iid=7)
    flow.write("mr.json", {"mr_iid": 12, "source_branch": "riskgate/7-version-endpoint"})

    assert flow("find-mr") == "found"
    state = flow.state()
    assert (state["mr_iid"], state["source_branch"]) == (12, "riskgate/7-version-endpoint")
    assert state["mr_url"] == f"{WEB}/-/merge_requests/12"


def test_find_mr_searches_by_branch_prefix(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(10, source_branch="riskgate/70-other")
    gitlab.add_mr(12, source_branch="riskgate/7-version-endpoint")
    flow.set_state(issue_iid=7)

    assert flow("find-mr") == "found"
    assert flow.state()["mr_iid"] == 12


def test_find_mr_searches_labelled_mrs_by_issue_reference(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(10, description="Closes #70")
    gitlab.add_mr(11, description="Closes #7", labels=["other"])
    gitlab.add_mr(12, description="Closes #7\n\nAdds the endpoint.")
    flow.set_state(issue_iid=7)

    assert flow("find-mr") == "found"
    assert flow.state()["mr_iid"] == 12


def test_find_mr_ignores_a_closed_mr_from_mr_json(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, state="closed", source_branch="riskgate/7-old")
    gitlab.add_mr(13, source_branch="riskgate/7-new")
    flow.set_state(issue_iid=7)
    flow.write("mr.json", {"mr_iid": 12})

    assert flow("find-mr") == "found"
    assert flow.state()["mr_iid"] == 13


def test_find_mr_reports_missing(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.set_state(issue_iid=7)
    flow.write("mr.json", "not json")

    assert flow("find-mr") == "missing"
    assert flow.state()["blocker"] == "The developer agent did not open a merge request for this issue."


def test_find_mr_needs_the_issue(flow: Flow) -> None:
    assert flow("find-mr") == "error"


# --------------------------------------------------------------------------- post-semantic


def test_post_semantic_posts_the_verdict_for_the_head_commit(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, sha="cafe123")
    flow.set_state(issue_iid=7, mr_iid=12)
    flow.write("semantic.json", SEMANTIC)

    assert flow("post-semantic") == "posted"
    [note] = gitlab.mr_notes[12]
    assert note["body"].startswith(SEMANTIC_MARKER)
    verdict = parse_semantic_note(note["body"])
    assert verdict is not None
    assert (verdict.score, verdict.sha, verdict.mr_iid, verdict.change_type) == (
        0.22,
        "cafe123",
        12,
        "feature",
    )
    assert not flow.exists("semantic.json")
    assert flow.exists("semantic-1.json")
    assert flow.state()["semantic_rounds"] == 1


@pytest.mark.parametrize("content", [None, "{broken", '{"level": "low"}', '"just text"'])
def test_post_semantic_reports_an_unusable_verdict(
    flow: Flow, gitlab: FakeGitLab, content: str | None
) -> None:
    gitlab.add_mr(12)
    flow.set_state(issue_iid=7, mr_iid=12)
    if content is not None:
        flow.write("semantic.json", content)

    assert flow("post-semantic") == "skipped"
    [note] = gitlab.mr_notes[12]
    assert note["body"].startswith("### RiskGate semantic review unavailable")
    assert parse_semantic_note(note["body"]) is None
    assert not flow.exists("semantic.json")


def test_post_semantic_archives_each_round(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12)
    flow.set_state(issue_iid=7, mr_iid=12)
    for _ in range(2):
        flow.write("semantic.json", SEMANTIC)
        assert flow("post-semantic") == "posted"

    assert flow.exists("semantic-1.json") and flow.exists("semantic-2.json")
    assert len(gitlab.mr_notes[12]) == 2


def test_post_semantic_archives_the_file_even_when_the_api_fails(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12)
    gitlab.failing.add("create_mr_note")
    flow.set_state(issue_iid=7, mr_iid=12)
    flow.write("semantic.json", SEMANTIC)

    assert flow("post-semantic") == "error"
    assert not flow.exists("semantic.json")
    assert "post-semantic failed unexpectedly" in flow.state()["blocker"]


# --------------------------------------------------------------------------- wait-pipeline


def iso(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat(timespec="seconds")


def pipeline(pipeline_id: int, status: str, sha: str = "head-sha") -> dict:
    return {"id": pipeline_id, "sha": sha, "status": status, "web_url": f"{WEB}/-/pipelines/{pipeline_id}"}


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("success", "passed"),
        ("manual", "passed"),
        ("failed", "failed"),
        ("canceled", "canceled"),
        ("skipped", "canceled"),
    ],
)
def test_wait_pipeline_maps_finished_pipelines(
    flow: Flow, gitlab: FakeGitLab, status: str, expected: str
) -> None:
    gitlab.add_mr(12)
    gitlab.pipelines[12] = [pipeline(500, status)]
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("wait-pipeline") == expected
    state = flow.state()
    assert (state["pipeline_id"], state["pipeline_status"]) == (500, status)
    assert flow.clock.sleeps == []


def test_wait_pipeline_uses_the_newest_pipeline_of_the_head_commit(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, sha="new")
    gitlab.pipelines[12] = [
        pipeline(600, "failed", sha="old"),
        pipeline(601, "failed", sha="new"),
        pipeline(602, "success", sha="new"),
    ]
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("wait-pipeline") == "passed"
    assert flow.state()["pipeline_id"] == 602


def test_wait_pipeline_polls_until_the_pipeline_finishes(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12)
    gitlab.pipelines[12] = [pipeline(500, "running")]
    flow.set_state(issue_iid=7, mr_iid=12)

    def finish_after_two_polls() -> None:
        if len(flow.clock.sleeps) == 2:
            gitlab.pipelines[12][0]["status"] = "success"

    flow.clock.on_sleep = finish_after_two_polls

    assert flow("wait-pipeline") == "passed"
    assert flow.clock.sleeps == [10.0, 10.0]


@pytest.mark.parametrize(("pipelines", "expected"), [([], "none"), ([pipeline(500, "pending")], "running")])
def test_wait_pipeline_gives_up_after_max_seconds(
    flow: Flow, gitlab: FakeGitLab, pipelines: list[dict], expected: str
) -> None:
    gitlab.add_mr(12)
    gitlab.pipelines[12] = pipelines
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("wait-pipeline", "--max-seconds", "30") == expected
    assert sum(flow.clock.sleeps) <= 30
    assert flow.state()["wait_started_at"] == iso(flow.clock.now - sum(flow.clock.sleeps))


def test_wait_pipeline_times_out_after_the_policy_budget(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12)
    gitlab.pipelines[12] = [pipeline(500, "running")]
    started = flow.clock.now - 46 * 60  # policy flow.max_pipeline_wait_minutes is 45
    flow.set_state(issue_iid=7, mr_iid=12, wait_started_at=iso(started))

    assert flow("wait-pipeline") == "timeout"
    assert flow.state()["blocker"] == "The merge request pipeline did not finish within 45 minutes."


def test_wait_pipeline_needs_a_merge_request(flow: Flow) -> None:
    flow.set_state(issue_iid=7)

    assert flow("wait-pipeline") == "error"


# --------------------------------------------------------------------------- fix-attempt


def test_fix_attempt_spends_the_budget_then_reports_exhaustion(flow: Flow) -> None:
    flow.set_state(issue_iid=7, mr_iid=12, fix_attempts=0, wait_started_at="2025-10-09T08:00:00+00:00")

    assert flow("fix-attempt") == "retry"
    assert flow.state()["fix_attempts"] == 1
    assert flow.state()["wait_started_at"] is None
    assert flow("fix-attempt") == "retry"
    assert flow("fix-attempt") == "exhausted"
    state = flow.state()
    assert state["fix_attempts"] == 2
    assert (
        state["blocker"] == "The merge request pipeline still fails after 2 automatic fix attempts (limit 2)."
    )


def test_fix_attempt_follows_the_policy_limit(flow: Flow) -> None:
    policy = flow.root / ".riskgate" / "policy.yml"
    policy.write_text(
        policy.read_text(encoding="utf-8").replace("max_fix_attempts: 2", "max_fix_attempts: 0")
    )
    flow.set_state(issue_iid=7)

    assert flow("fix-attempt") == "exhausted"


# --------------------------------------------------------------------------- handoff


def test_handoff_reports_the_gate_label_and_rollout(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_issue(7)
    gitlab.add_mr(12, labels=["riskgate", "riskgate::supervised"])
    gitlab.mr_notes[12].append({"id": 1, "body": decision_note("supervised")})
    flow.set_state(
        issue_iid=7, mr_iid=12, fix_attempts=1, pipeline_id=500, pipeline_url=f"{WEB}/-/pipelines/500"
    )

    assert flow("handoff") == "supervised"
    [note] = gitlab.issue_notes[7]
    body = note["body"]
    assert body.startswith(flowctl.HANDOFF_MARKER)
    assert "**SUPERVISED**" in body and "score 0.452" in body
    assert "a human approves the production promotion" in body
    assert "canary 25% · bake 8 min" in body
    assert f"[#500]({WEB}/-/pipelines/500)" in body
    assert "Automatic fix attempts: 1" in body
    assert flow.state()["autonomy"] == "supervised"


def test_handoff_falls_back_to_the_report_note(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12)
    gitlab.mr_notes[12].append({"id": 1, "body": decision_note("hands-off", 0.12)})
    gitlab.mr_notes[12].append({"id": 2, "body": "LGTM"})
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("handoff") == "hands-off"


def test_handoff_upserts_one_note_and_reports_unknown_without_a_decision(
    flow: Flow, gitlab: FakeGitLab
) -> None:
    gitlab.add_mr(12)
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("handoff") == "unknown"
    assert flow("handoff") == "unknown"
    [note] = gitlab.issue_notes[7]
    assert "has not published a decision" in note["body"]


def test_handoff_reports_blocked_merge_requests_as_unknown(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, labels=["riskgate", "riskgate::blocked"])
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("handoff") == "unknown"
    assert "**BLOCKED**" in gitlab.issue_notes[7][0]["body"]


def test_report_marker_is_the_gate_contract() -> None:
    assert decision_note().startswith(REPORT_MARKER)


# --------------------------------------------------------------------------- escalate


def test_escalate_explains_the_blocker_and_pins_the_mr_to_assisted(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12, labels=["riskgate", "riskgate::hands-off"])
    flow.set_state(
        issue_iid=7,
        mr_iid=12,
        fix_attempts=2,
        blocker="The merge request pipeline still fails after 2 automatic fix attempts (limit 2).",
    )
    flow.write("fix-1.json", {"attempt": 1, "summary": "Fixed an import.", "files": ["src/a.py"]})

    assert flow("escalate", "--reason", "auto") == "done"
    issue_note = gitlab.issue_notes[7][0]["body"]
    assert issue_note.startswith("### RiskGate needs a human")
    assert "still fails after 2 automatic fix attempts" in issue_note
    assert "1. Fixed an import." in issue_note and "2. no summary recorded" in issue_note
    assert gitlab.mr_notes[12][0]["body"] == issue_note
    assert gitlab.mrs[12]["labels"] == ["riskgate", "riskgate::assisted"]
    assert "riskgate::assisted" not in gitlab.label_updates[0]["remove"]


def test_escalate_after_a_rejected_plan(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.set_state(issue_iid=7)

    assert flow("escalate", "--reason", "rejected") == "done"
    assert flowctl.REJECTED_TEXT in gitlab.issue_notes[7][0]["body"]
    assert gitlab.label_updates == []


def test_escalate_blocks_an_existing_mr_when_rejected(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.add_mr(12)
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("escalate", "--reason", "rejected") == "done"
    assert gitlab.label_updates[0]["add"] == ["riskgate::blocked"]


def test_escalate_never_fails(flow: Flow, gitlab: FakeGitLab) -> None:
    gitlab.failing.update({"create_issue_note", "create_mr_note", "update_mr_labels"})
    flow.set_state(issue_iid=7, mr_iid=12)

    assert flow("escalate") == "done"
    assert flow.state()["escalated"] == "auto"


def test_escalate_reports_the_last_pipeline_and_survives_a_broken_fix_file(
    flow: Flow, gitlab: FakeGitLab
) -> None:
    gitlab.add_mr(12)
    flow.set_state(
        issue_iid=7,
        mr_iid=12,
        mr_url=f"{WEB}/-/merge_requests/12",
        fix_attempts=1,
        pipeline_id=501,
        pipeline_url=f"{WEB}/-/pipelines/501",
        pipeline_status="canceled",
        blocker="The merge request pipeline ended as canceled.",
    )
    flow.write("fix-1.json", "{not json")

    assert flow("escalate") == "done"
    body = gitlab.issue_notes[7][0]["body"]
    assert f"- Last pipeline: [#501]({WEB}/-/pipelines/501) (canceled)" in body
    assert f"[!12]({WEB}/-/merge_requests/12), labelled `riskgate::assisted`" in body
    assert "1. no summary recorded" in body


def test_escalate_with_a_corrupt_state_file(flow: Flow, gitlab: FakeGitLab) -> None:
    flow.write("state.json", "{broken")

    assert flow("escalate") == "done"
    assert gitlab.calls == []


def test_escalate_without_context_only_logs(flow: Flow, gitlab: FakeGitLab) -> None:
    assert flow("escalate") == "done"
    assert gitlab.calls == []
    assert "only logged" in flow.log
