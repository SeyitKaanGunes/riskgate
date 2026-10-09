from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx

from riskgate.cli import INCIDENT_MARKER, incident_goal, main
from riskgate.policy import Policy
from riskgate.report import SUMMARY_MARKER

from .helpers import API, LEDGER, PROJECT, PROJECT_URL, SHA, make_decision, member, write_json

MR = {
    "iid": 7,
    "state": "merged",
    "merge_commit_sha": SHA,
    "title": "Add the stats endpoint",
    "description": "Closes #3",
    "web_url": f"{PROJECT_URL}/-/merge_requests/7",
}


@pytest.fixture
def router(ci_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[respx.MockRouter]:
    monkeypatch.setenv("CI_COMMIT_SHA", SHA)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{PROJECT}/members/all/1").respond(json=member())
        yield mock


def sent(route: respx.Route) -> dict:
    return json.loads(route.calls.last.request.content)


# --------------------------------------------------------------------------- summarize


@pytest.fixture
def summary_api(router: respx.MockRouter, policy: Policy) -> dict[str, respx.Route]:
    return {
        "mrs": router.get(f"{PROJECT}/repository/commits/{SHA}/merge_requests").respond(json=[MR]),
        "decision": router.get(f"{LEDGER}/api/decisions/7").respond(json=make_decision(policy).to_dict()),
        "issue_notes": router.get(f"{PROJECT}/issues/3/notes").respond(json=[]),
        "post": router.post(f"{PROJECT}/issues/3/notes").respond(201, json={"id": 1}),
        "outcome": router.patch(f"{LEDGER}/api/decisions/7").respond(json={"outcome": "promoted"}),
    }


def test_summarize_posts_the_summary_and_updates_the_ledger(
    summary_api: dict[str, respx.Route], run_cli: Callable[..., int]
) -> None:
    code = run_cli(
        "summarize", "--outcome", "promoted", "--env-url", "https://ledger.run.app", "--release", "v0.3.0"
    )
    assert code == 0
    body = sent(summary_api["post"])["body"]
    assert body.startswith(SUMMARY_MARKER)
    assert body.count("| ✓ ") == 9
    links = sent(summary_api["outcome"])["links"]
    assert links == {
        "plan": f"{PROJECT_URL}/-/issues/3",
        "create": f"{PROJECT_URL}/-/merge_requests/7",
        "verify": f"{PROJECT_URL}/-/pipelines/900",
        "package": f"{PROJECT_URL}/-/pipelines/901",
        "secure": f"{PROJECT_URL}/-/pipelines/900",
        "release": f"{PROJECT_URL}/-/releases/v0.3.0",
        "configure": f"{PROJECT_URL}/-/blob/{SHA}/.riskgate/policy.yml",
        "monitor": f"{PROJECT_URL}/-/pipelines/901",
        "govern": f"{LEDGER}/decisions/7",
        "environment": "https://ledger.run.app",
    }
    assert sent(summary_api["outcome"])["outcome"] == "promoted"
    assert sent(summary_api["outcome"])["release"] == "v0.3.0"


def test_awaiting_review_maps_to_the_ledger_vocabulary(
    summary_api: dict[str, respx.Route], router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    router.get(f"{PROJECT}/merge_requests/7").respond(json={**MR, "state": "opened"})
    assert run_cli("summarize", "--outcome", "awaiting_review", "--mr", "7") == 0
    assert sent(summary_api["outcome"])["outcome"] == "human_review"
    assert "monitor" not in sent(summary_api["outcome"])["links"]
    assert summary_api["mrs"].call_count == 0


def test_summarize_edits_an_existing_summary(
    summary_api: dict[str, respx.Route], router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    summary_api["issue_notes"].respond(json=[{"id": 9, "body": f"{SUMMARY_MARKER}\nold"}])
    edit = router.put(f"{PROJECT}/issues/3/notes/9").respond(json={"id": 9})
    assert run_cli("summarize", "--outcome", "rolled_back") == 0
    assert "rolled back" in sent(edit)["body"]
    assert summary_api["post"].call_count == 0


def test_summarize_without_a_write_token_still_updates_the_ledger(
    summary_api: dict[str, respx.Route], run_cli: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RISKGATE_GITLAB_TOKEN")
    assert run_cli("summarize", "--outcome", "deployed_staging") == 0
    assert summary_api["post"].call_count == 0
    assert summary_api["outcome"].call_count == 1


def test_summarize_without_an_mr_does_nothing(
    router: respx.MockRouter, run_cli: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    router.get(f"{PROJECT}/repository/commits/{SHA}/merge_requests").respond(json=[])
    assert run_cli("summarize", "--outcome", "promoted") == 0
    assert "nothing to summarize" in caplog.text
    assert all(call.request.method == "GET" for call in router.calls)


def test_summarize_without_an_issue_or_decision(
    summary_api: dict[str, respx.Route], router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    summary_api["mrs"].respond(json=[{**MR, "description": "no closing pattern"}])
    summary_api["decision"].respond(404)
    router.get(f"{PROJECT}/merge_requests/7/notes").respond(json=[])
    assert run_cli("summarize", "--outcome", "promoted") == 0
    assert summary_api["post"].call_count == 0
    assert summary_api["outcome"].call_count == 1


def test_summarize_dry_run(summary_api: dict[str, respx.Route], run_cli: Callable[..., int]) -> None:
    assert run_cli("--dry-run", "summarize", "--outcome", "promoted") == 0
    assert summary_api["post"].call_count == 0 and summary_api["outcome"].call_count == 0


# --------------------------------------------------------------------------- ledger-outcome


def test_ledger_outcome(router: respx.MockRouter, run_cli: Callable[..., int]) -> None:
    route = router.patch(f"{LEDGER}/api/decisions/7").respond(json={"outcome": "merged"})
    assert (
        run_cli("ledger-outcome", "--mr", "7", "--outcome", "merged", "--detail", "merged by auto-merge") == 0
    )
    assert sent(route) == {"outcome": "merged", "detail": "merged by auto-merge"}
    assert run_cli("ledger-outcome", "--mr", "7", "--outcome", "awaiting_review") == 0
    assert sent(route)["outcome"] == "human_review"
    route.respond(500)
    assert run_cli("ledger-outcome", "--mr", "7", "--outcome", "merged") == 1
    assert run_cli("ledger-outcome", "--mr", "7", "--outcome", "exploded") == 2


def test_ledger_outcome_needs_a_ledger(run_cli: Callable[..., int], caplog: pytest.LogCaptureFixture) -> None:
    assert run_cli("ledger-outcome", "--mr", "7", "--outcome", "merged") == 1
    assert "RISKGATE_LEDGER_URL" in caplog.text


def test_ledger_outcome_dry_run(router: respx.MockRouter, run_cli: Callable[..., int]) -> None:
    assert run_cli("ledger-outcome", "--dry-run", "--mr", "7", "--outcome", "merged") == 0
    assert not router.calls


# --------------------------------------------------------------------------- incident


@pytest.fixture
def incident_api(router: respx.MockRouter) -> dict[str, respx.Route]:
    return {
        "mr": router.get(f"{PROJECT}/merge_requests/7").respond(json=MR),
        "issue": router.post(f"{PROJECT}/issues").respond(
            201, json={"iid": 31, "web_url": f"{PROJECT_URL}/-/issues/31"}
        ),
        "outcome": router.patch(f"{LEDGER}/api/decisions/7").respond(json={"outcome": "rolled_back"}),
        "flow": router.post(f"{API}/ai/duo_workflows/workflows").respond(201, json={"id": 555}),
        "note": router.post(f"{PROJECT}/issues/31/notes").respond(201, json={"id": 1}),
    }


def test_incident_opens_the_issue_records_and_starts_the_flow(
    incident_api: dict[str, respx.Route],
    run_cli: Callable[..., int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("RISKGATE_INCIDENT_FLOW_CONSUMER_ID", "gid://gitlab/Ai::Catalog::ItemConsumer/88")
    analysis = write_json(
        tmp_path / "analysis.json",
        {"status": "degraded", "reasons": ["error ratio 0.31 > 0.0408"], "load": {"requests": 120}},
    )
    code = run_cli(
        "incident",
        "--mr",
        "7",
        "--revision",
        "riskgate-ledger-00042-abc",
        "--reason",
        "error ratio 0.31\nabove budget",
        "--analysis",
        str(analysis),
        "--start-flow",
    )
    assert code == 0
    assert capsys.readouterr().out == "31\n"

    issue = sent(incident_api["issue"])
    assert issue["issue_type"] == "incident"
    assert issue["labels"] == "riskgate-incident,riskgate"
    assert "!7" in issue["title"]
    assert "- merge request: !7" in issue["description"]
    assert "- revision: riskgate-ledger-00042-abc" in issue["description"]

    assert sent(incident_api["outcome"]) == {
        "outcome": "rolled_back",
        "detail": "error ratio 0.31 above budget",
        "links": {"incident": f"{PROJECT_URL}/-/issues/31"},
    }
    flow = sent(incident_api["flow"])
    assert flow["ai_catalog_item_consumer_id"] == 88 and flow["project_id"] == "42" and flow["start_workflow"]
    assert json.loads(flow["goal"]) == {
        "kind": "riskgate-incident",
        "incident_iid": 31,
        "mr_iid": 7,
        "revision": "riskgate-ledger-00042-abc",
        "environment": "production",
        "reason": "error ratio 0.31 above budget",
    }
    evidence = sent(incident_api["note"])["body"]
    assert evidence.startswith(INCIDENT_MARKER)
    assert "**Canary verdict:** degraded" in evidence and "error ratio 0.31 > 0.0408" in evidence
    assert f"{PROJECT_URL}/-/automate/agent-sessions/555" in evidence
    assert '"requests": 120' in evidence


def test_incident_without_a_consumer_id_skips_the_flow(
    incident_api: dict[str, respx.Route], run_cli: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    assert run_cli("incident", "--mr", "7", "--revision", "r1", "--reason", "5xx", "--start-flow") == 0
    assert incident_api["flow"].call_count == 0
    assert "RISKGATE_INCIDENT_FLOW_CONSUMER_ID is not set" in caplog.text
    assert "Incident flow" not in sent(incident_api["note"])["body"]


def test_incident_flow_failure_is_not_fatal(
    incident_api: dict[str, respx.Route], run_cli: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RISKGATE_INCIDENT_FLOW_CONSUMER_ID", "88")
    incident_api["flow"].respond(401, json={"message": "401 Unauthorized"})
    assert run_cli("incident", "--mr", "7", "--revision", "r1", "--reason", "5xx", "--start-flow") == 0
    assert incident_api["note"].call_count == 1


def test_incident_without_a_pat_still_records_the_rollback(
    incident_api: dict[str, respx.Route], run_cli: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RISKGATE_GITLAB_TOKEN")
    assert run_cli("incident", "--mr", "7", "--revision", "r1", "--reason", "5xx") == 1
    assert incident_api["issue"].call_count == 0
    assert sent(incident_api["outcome"]) == {"outcome": "rolled_back", "detail": "5xx"}


def test_incident_issue_failure_is_an_error(
    incident_api: dict[str, respx.Route], run_cli: Callable[..., int]
) -> None:
    incident_api["issue"].respond(403, json={"message": "403 Forbidden"})
    assert run_cli("incident", "--mr", "7", "--revision", "r1", "--reason", "5xx") == 1
    assert incident_api["outcome"].call_count == 1


def test_incident_dry_run(
    incident_api: dict[str, respx.Route],
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("RISKGATE_DRY_RUN", "1")
    monkeypatch.setenv("RISKGATE_INCIDENT_FLOW_CONSUMER_ID", "88")
    assert run_cli("incident", "--mr", "7", "--revision", "r1", "--reason", "5xx", "--start-flow") == 0
    assert capsys.readouterr().out == ""
    for name in ("issue", "outcome", "flow", "note"):
        assert incident_api[name].call_count == 0, name


def test_incident_goal_shape() -> None:
    assert json.loads(incident_goal(None, 7, "r", "x")) == {
        "kind": "riskgate-incident",
        "incident_iid": None,
        "mr_iid": 7,
        "revision": "r",
        "environment": "production",
        "reason": "x",
    }


# --------------------------------------------------------------------------- calibrate


def _decisions(failures: int, total: int = 10) -> list[dict]:
    return [
        {"autonomy": "hands-off", "outcome": "rolled_back" if index < failures else "promoted", "score": 0.2}
        for index in range(total)
    ]


def test_calibrate_without_enough_evidence(
    router: respx.MockRouter, run_cli: Callable[..., int], policy_path: Path, tmp_path: Path
) -> None:
    route = router.get(f"{LEDGER}/api/decisions").respond(json=_decisions(0, total=3))
    assert run_cli("calibrate", "--out-dir", str(tmp_path), "--open-mr") == 0
    assert route.calls.last.request.url.params["limit"] == "1000"
    assert (tmp_path / "proposed-policy.yml").read_text(encoding="utf-8") == policy_path.read_text(
        encoding="utf-8"
    )
    assert "**No change**" in (tmp_path / "rationale.md").read_text(encoding="utf-8")
    assert all(call.request.method == "GET" for call in router.calls)


def test_calibrate_proposes_and_opens_an_mr(
    router: respx.MockRouter,
    run_cli: Callable[..., int],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    router.get(f"{LEDGER}/api/decisions").respond(json=_decisions(3))
    commit = router.post(f"{PROJECT}/repository/commits").respond(201, json={"id": "c1"})
    mr = router.post(f"{PROJECT}/merge_requests").respond(
        201, json={"iid": 40, "web_url": f"{PROJECT_URL}/-/merge_requests/40"}
    )

    assert run_cli("calibrate", "--out-dir", str(tmp_path), "--open-mr") == 0

    proposed = (tmp_path / "proposed-policy.yml").read_text(encoding="utf-8")
    assert "hands_off_below: 0.25" in proposed and "# log1p(lines added+removed)" in proposed
    rationale = (tmp_path / "rationale.md").read_text(encoding="utf-8")
    assert "**Lower**" in rationale
    branch = f"riskgate/calibration-{datetime.now(UTC):%Y-%m-%d}"
    assert sent(commit) == {
        "branch": branch,
        "commit_message": "RiskGate calibration: hands_off_below 0.30 → 0.25",
        "actions": [{"action": "update", "file_path": ".riskgate/policy.yml", "content": proposed}],
        "start_branch": "main",
    }
    assert sent(mr) == {
        "source_branch": branch,
        "target_branch": "main",
        "title": "RiskGate calibration: hands_off_below 0.30 → 0.25",
        "description": rationale,
        "labels": "riskgate",
    }
    assert capsys.readouterr().out == f"{PROJECT_URL}/-/merge_requests/40\n"


def test_calibrate_without_open_mr_only_writes_files(
    router: respx.MockRouter, run_cli: Callable[..., int], tmp_path: Path
) -> None:
    router.get(f"{LEDGER}/api/decisions").respond(json=_decisions(3))
    assert run_cli("calibrate", "--out-dir", str(tmp_path)) == 0
    assert "hands_off_below: 0.25" in (tmp_path / "proposed-policy.yml").read_text(encoding="utf-8")
    assert all(call.request.method == "GET" for call in router.calls)


def test_calibrate_open_mr_needs_a_pat(
    router: respx.MockRouter, run_cli: Callable[..., int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RISKGATE_GITLAB_TOKEN")
    router.get(f"{LEDGER}/api/decisions").respond(json=_decisions(3))
    assert run_cli("calibrate", "--out-dir", str(tmp_path), "--open-mr") == 1
    assert (tmp_path / "rationale.md").exists()


def test_calibrate_reports_a_failed_mr(
    router: respx.MockRouter, run_cli: Callable[..., int], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    router.get(f"{LEDGER}/api/decisions").respond(json=_decisions(3))
    router.post(f"{PROJECT}/repository/commits").mock(
        return_value=httpx.Response(
            400, json={"message": "A branch called 'riskgate/calibration' already exists"}
        )
    )
    assert run_cli("calibrate", "--out-dir", str(tmp_path), "--open-mr") == 1
    assert "already exists" in caplog.text


def test_calibrate_needs_the_ledger(
    run_cli: Callable[..., int], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert run_cli("calibrate", "--out-dir", str(tmp_path)) == 1
    assert "calibration reads the Ledger" in caplog.text


def test_calibrate_rewrites_a_policy_it_cannot_edit_in_place(
    router: respx.MockRouter, policy_path: Path, tmp_path: Path
) -> None:
    text = policy_path.read_text(encoding="utf-8")
    flow_style = text.replace(
        "thresholds:\n  hands_off_below: 0.30\n  assisted_at_or_above: 0.70\n",
        "thresholds: {hands_off_below: 0.30, assisted_at_or_above: 0.70}\n",
    )
    assert flow_style != text
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text(flow_style, encoding="utf-8")
    router.get(f"{LEDGER}/api/decisions").respond(json=_decisions(3))
    out = tmp_path / "out"
    assert (
        main(
            [
                "--policy",
                str(policy_file),
                "--config",
                str(tmp_path / "none.yml"),
                "calibrate",
                "--out-dir",
                str(out),
            ]
        )
        == 0
    )
    proposed = (out / "proposed-policy.yml").read_text(encoding="utf-8")
    assert "hands_off_below: 0.25" in proposed and "#" not in proposed


def test_incident_with_an_unreadable_analysis_still_opens(
    incident_api: dict[str, respx.Route],
    run_cli: Callable[..., int],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = tmp_path / "analysis.json"
    broken.write_text("{not json", encoding="utf-8")
    assert (
        run_cli("incident", "--mr", "7", "--revision", "r1", "--reason", "5xx", "--analysis", str(broken))
        == 0
    )
    assert incident_api["issue"].call_count == 1
    assert "Canary analysis" not in sent(incident_api["note"])["body"]
    assert "opening the incident without it" in caplog.text
