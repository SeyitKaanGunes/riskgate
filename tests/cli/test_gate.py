from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import respx

from riskgate.cli import REVIEW_MARKER, NoteAuthorTrust, count_fix_attempts, find_semantic_verdict
from riskgate.gitlab import GitLabClient, GitLabError
from riskgate.report import REPORT_MARKER

from .helpers import (
    LEDGER,
    MEMBER,
    OUTSIDER,
    PROJECT,
    PROJECT_URL,
    commit_all,
    git,
    member,
    note,
    semantic_body,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

COBERTURA = '<?xml version="1.0" ?>\n<coverage line-rate="0.9" branch-rate="0" version="7"></coverage>\n'
MR_IID = 7


@dataclass
class MrRepo:
    path: Path
    base: str
    head: str


def _build_repo(root: Path, changes: dict[str, str], message: str) -> MrRepo:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "src" / "app").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / ".riskgate").mkdir()
    (repo / "src" / "app" / "core.py").write_text(
        "def total(items):\n    return sum(items)\n", encoding="utf-8"
    )
    (repo / "tests" / "test_core.py").write_text("def test_total():\n    assert True\n", encoding="utf-8")
    (repo / ".riskgate" / "policy.yml").write_text("version: 1\n", encoding="utf-8")
    base = commit_all(repo, "base")
    git(repo, "checkout", "-q", "-b", "feature")
    if changes:
        for path, text in changes.items():
            (repo / path).write_text(text, encoding="utf-8")
        commit_all(repo, "feature")
    (repo / "src" / "app" / "core.py").write_text(
        "def total(items):\n    return sum(items, 0)\n\n\ndef mean(items):\n    return total(items) / len(items)\n",
        encoding="utf-8",
    )
    head = commit_all(repo, f"{message}\n\nRiskGate-Fix-Attempt: 1")
    (repo / "coverage.xml").write_text(COBERTURA, encoding="utf-8")
    return MrRepo(repo, base, head)


@pytest.fixture
def make_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ci_env: None
) -> Callable[[dict[str, str]], MrRepo]:
    def make(changes: dict[str, str]) -> MrRepo:
        repo = _build_repo(tmp_path, changes, "fix the mean")
        monkeypatch.chdir(repo.path)
        monkeypatch.setenv("CI_MERGE_REQUEST_DIFF_BASE_SHA", repo.base)
        monkeypatch.setenv("CI_COMMIT_SHA", repo.head)
        monkeypatch.setenv("CI_MERGE_REQUEST_IID", str(MR_IID))
        return repo

    return make


@pytest.fixture
def small_change(make_repo: Callable[[dict[str, str]], MrRepo]) -> MrRepo:
    return make_repo({"tests/test_core.py": "def test_total():\n    assert total([1, 2]) == 3\n"})


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mock:
        yield mock


def mr_api(
    router: respx.MockRouter, head: str, notes: list[dict], description: str = "Adds mean.\n\nCloses #3"
) -> dict:
    """Routes for one gate run; returns them by name."""
    routes = {
        "coverage": router.get(f"{PROJECT}/jobs/artifacts/main/raw/coverage.xml").respond(
            content=COBERTURA.encode()
        ),
        "sbom": router.get(f"{PROJECT}/jobs/artifacts/main/raw/gl-sbom-image.cdx.json").respond(404),
        "mr": router.get(f"{PROJECT}/merge_requests/{MR_IID}").respond(
            json={
                "iid": MR_IID,
                "description": description,
                "sha": head,
                "web_url": f"{PROJECT_URL}/-/merge_requests/7",
            }
        ),
        "notes": router.get(f"{PROJECT}/merge_requests/{MR_IID}/notes").respond(json=notes),
        "member": router.get(f"{PROJECT}/members/all/{MEMBER['id']}").respond(json=member()),
        "outsider": router.get(f"{PROJECT}/members/all/{OUTSIDER['id']}").respond(404),
        "trust": router.get(f"{LEDGER}/api/trust").respond(
            json={
                "areas": [
                    {"area": "src/app", "successes": 8, "failures": 0, "failure_rate": 0.0556},
                    {"area": "tests", "successes": 9, "failures": 0, "failure_rate": 0.0526},
                ]
            }
        ),
        "create_note": router.post(f"{PROJECT}/merge_requests/{MR_IID}/notes").respond(201, json={"id": 500}),
        "labels": router.put(f"{PROJECT}/merge_requests/{MR_IID}").respond(json={}),
        "merge": router.put(f"{PROJECT}/merge_requests/{MR_IID}/merge").respond(
            json={"merge_when_pipeline_succeeds": True}
        ),
        "record": router.post(f"{LEDGER}/api/decisions").respond(201, json={"id": "mr-7"}),
    }
    return routes


def sent(route: respx.Route) -> dict:
    return json.loads(route.calls.last.request.content)


def decision_json(repo: MrRepo, out: str = "riskgate-out") -> dict:
    return json.loads((repo.path / out / "decision.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- full runs


def test_low_risk_change_is_published_auto_merged_and_recorded(
    small_change: MrRepo, router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    notes = [
        note(3, semantic_body(0.0, small_change.head), OUTSIDER),  # an outsider tries to lower the score
        note(2, semantic_body(0.1, small_change.head, change_type="feature")),
        note(1, semantic_body(0.9, "0" * 40)),
    ]
    routes = mr_api(router, small_change.head, notes)

    assert run_cli("gate", "--semantic-wait", "0") == 0

    decision = decision_json(small_change)
    assert decision["autonomy"] == "hands-off"
    assert decision["semantic_score"] == 0.1
    assert decision["context"] == {
        "project_id": "42",
        "mr_iid": 7,
        "issue_iid": 3,
        "sha": small_change.head,
        "pipeline_id": "901",
        "pipeline_url": f"{PROJECT_URL}/-/pipelines/901",
        "mr_url": f"{PROJECT_URL}/-/merge_requests/7",
        "issue_url": f"{PROJECT_URL}/-/issues/3",
        "created_at": decision["context"]["created_at"],
    }
    out = small_change.path / "riskgate-out"
    assert {p.name for p in out.iterdir()} == {
        "decision.json",
        "report.md",
        "riskgate.env",
        "rollout.json",
        "features.json",
        "baseline",
    }
    assert (out / "baseline" / "coverage.xml").read_text(encoding="utf-8") == COBERTURA
    assert "RISKGATE_AUTONOMY=hands-off" in (out / "riskgate.env").read_text(encoding="utf-8")
    features = json.loads((out / "features.json").read_text(encoding="utf-8"))
    assert features["raw"]["fix_attempts"] == 1
    assert features["raw"]["coverage_drop"] == 0.0
    assert features["raw"]["area_failure_rate"] == 0.0556
    assert routes["trust"].calls.last.request.url.params["paths"] == "src/app/core.py,tests/test_core.py"
    assert "area_trust" not in decision["missing_inputs"]

    assert routes["coverage"].calls.last.request.headers["JOB-TOKEN"] == "job-token"
    assert routes["coverage"].calls.last.request.url.params["job"] == "test"
    assert routes["outsider"].call_count == 1 and routes["member"].call_count == 1
    assert sent(routes["create_note"])["body"].startswith(REPORT_MARKER)
    assert sent(routes["labels"]) == {
        "add_labels": "riskgate::hands-off",
        "remove_labels": "riskgate::supervised,riskgate::assisted,riskgate::blocked",
    }
    assert sent(routes["merge"]) == {"auto_merge": True, "sha": small_change.head}
    recorded = sent(routes["record"])
    assert recorded["context"]["mr_iid"] == 7 and "outcome" not in recorded
    assert routes["record"].calls.last.request.headers["Authorization"] == "Bearer id-token"


def test_existing_report_note_is_edited(
    small_change: MrRepo, router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    routes = mr_api(router, small_change.head, [note(4, f"{REPORT_MARKER}\nold report")])
    edit = router.put(f"{PROJECT}/merge_requests/{MR_IID}/notes/4").respond(json={"id": 4})
    assert run_cli("gate", "--semantic-wait", "0") == 0
    assert sent(edit)["body"].startswith(REPORT_MARKER)
    assert routes["create_note"].call_count == 0


def test_policy_edit_is_assisted_and_asks_for_review_once(
    make_repo: Callable[[dict[str, str]], MrRepo], router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    repo = make_repo({".riskgate/policy.yml": "version: 1\n# loosen the gate\n"})
    routes = mr_api(router, repo.head, [note(2, semantic_body(0.2, repo.head))])

    assert run_cli("gate", "--semantic-wait", "0") == 0

    assert decision_json(repo)["autonomy"] == "assisted"
    assert routes["merge"].call_count == 0
    bodies = [json.loads(call.request.content)["body"] for call in routes["create_note"].calls]
    assert [body.splitlines()[0] for body in bodies] == [REPORT_MARKER, REVIEW_MARKER]
    assert "self-modification" in bodies[1]
    assert sent(routes["labels"])["add_labels"] == "riskgate::assisted"
    assert sent(routes["record"])["outcome"] == "human_review"

    routes["notes"].respond(
        json=[note(9, f"{REVIEW_MARKER}\nalready asked"), note(2, semantic_body(0.2, repo.head))]
    )
    assert run_cli("gate", "--semantic-wait", "0") == 0
    later = [json.loads(call.request.content)["body"] for call in routes["create_note"].calls[2:]]
    assert [body.splitlines()[0] for body in later] == [REPORT_MARKER]


def test_offline_without_tokens_or_project(
    small_change: MrRepo,
    router: respx.MockRouter,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (
        "CI_PROJECT_ID",
        "RISKGATE_GITLAB_TOKEN",
        "CI_JOB_TOKEN",
        "RISKGATE_LEDGER_URL",
        "RISKGATE_ID_TOKEN",
    ):
        monkeypatch.delenv(key)
    assert run_cli("gate", "--semantic-wait", "0", "--out-dir", "out") == 0
    decision = decision_json(small_change, "out")
    assert "semantic" in decision["missing_inputs"] and "area_trust" in decision["missing_inputs"]
    assert "baseline_coverage" in decision["missing_inputs"]
    assert not router.calls


def test_job_token_only_computes_but_does_not_write(
    small_change: MrRepo,
    router: respx.MockRouter,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RISKGATE_GITLAB_TOKEN")
    routes = mr_api(router, small_change.head, [note(2, semantic_body(0.1, small_change.head))])
    routes["member"].respond(403, json={"message": "403 Forbidden"})  # job tokens cannot read members
    assert run_cli("gate", "--semantic-wait", "0") == 0
    assert "semantic" in decision_json(small_change)["missing_inputs"]
    for name in ("create_note", "labels", "merge", "record"):
        assert routes[name].call_count == 0, name


def test_trusted_authors_env_works_without_member_lookups(
    small_change: MrRepo,
    router: respx.MockRouter,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RISKGATE_GITLAB_TOKEN")
    monkeypatch.setenv("RISKGATE_TRUSTED_AUTHORS", f" other , {MEMBER['username'].upper()}")
    routes = mr_api(router, small_change.head, [note(2, semantic_body(0.1, small_change.head))])
    assert run_cli("gate", "--semantic-wait", "0") == 0
    assert decision_json(small_change)["semantic_score"] == 0.1
    assert routes["member"].call_count == 0


def test_dry_run_reads_but_never_writes(
    small_change: MrRepo,
    router: respx.MockRouter,
    run_cli: Callable[..., int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    routes = mr_api(router, small_change.head, [])
    assert run_cli("gate", "--dry-run", "--semantic-wait", "0") == 0
    for name in ("create_note", "labels", "merge", "record"):
        assert routes[name].call_count == 0, name
    assert routes["notes"].call_count >= 1
    assert "dry run: would PUT" in caplog.text and "would record the decision" in caplog.text


def test_switches_skip_publish_and_enforce(
    small_change: MrRepo, router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    routes = mr_api(router, small_change.head, [])
    assert run_cli("gate", "--semantic-wait", "0", "--no-publish", "--no-enforce") == 0
    assert routes["create_note"].call_count == routes["labels"].call_count == routes["merge"].call_count == 0
    assert routes["record"].call_count == 1


def test_no_ledger_skips_trust_and_record(
    small_change: MrRepo, router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    routes = mr_api(router, small_change.head, [])
    assert run_cli("gate", "--semantic-wait", "0", "--no-ledger") == 0
    assert routes["trust"].call_count == routes["record"].call_count == 0
    assert "area_trust" in decision_json(small_change)["missing_inputs"]
    assert routes["merge"].call_count == 1


def test_remote_failures_never_fail_the_gate(
    small_change: MrRepo,
    router: respx.MockRouter,
    run_cli: Callable[..., int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    routes = mr_api(router, small_change.head, [])
    for name in ("coverage", "mr", "labels", "create_note"):
        routes[name].respond(500, text="boom")
    routes["merge"].respond(405, json={"message": "Method Not Allowed"})
    routes["notes"].mock(side_effect=httpx.ConnectError("refused"))
    routes["trust"].respond(503)
    routes["record"].respond(500)
    assert run_cli("gate", "--semantic-wait", "0") == 0
    decision = decision_json(small_change)
    assert {"baseline_coverage", "area_trust", "semantic"} <= set(decision["missing_inputs"])
    assert "setting auto-merge failed" in caplog.text


def test_verified_revert_is_fast_tracked(
    make_repo: Callable[[dict[str, str]], MrRepo], router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    repo = make_repo({})
    routes = mr_api(router, repo.head, [], description="Revert\n\nRiskGate-Revert-Of: !5\nRelates to #30")
    router.get(f"{PROJECT}/merge_requests/5").respond(
        json={"iid": 5, "state": "merged", "merge_commit_sha": "m" * 40}
    )
    router.get(f"{LEDGER}/api/decisions/5").respond(json={"outcome": "rolled_back"})
    diffs = [{"old_path": "src/app/core.py", "new_path": "src/app/core.py"}]
    router.get(f"{PROJECT}/merge_requests/{MR_IID}/diffs").respond(json=diffs)
    router.get(f"{PROJECT}/merge_requests/5/diffs").respond(json=diffs)
    router.get(f"{PROJECT}/repository/commits/{'m' * 40}").respond(json={"parent_ids": ["p" * 40]})
    router.get(f"{PROJECT}/repository/files/src%2Fapp%2Fcore.py/raw").respond(content=b"same\n")

    assert run_cli("gate", "--semantic-wait", "0") == 0

    decision = decision_json(repo)
    assert decision["autonomy"] == "hands-off"
    assert "verified-revert" in [rule["name"] for rule in decision["fired_rules"]]
    assert decision["context"]["revert_check"].startswith("verified revert of !5")
    assert routes["merge"].call_count == 1


def test_fake_revert_is_not_fast_tracked(
    make_repo: Callable[[dict[str, str]], MrRepo], router: respx.MockRouter, run_cli: Callable[..., int]
) -> None:
    repo = make_repo({})
    mr_api(router, repo.head, [], description="RiskGate-Revert-Of: !5")
    router.get(f"{PROJECT}/merge_requests/5").respond(
        json={"iid": 5, "state": "merged", "merge_commit_sha": "m" * 40}
    )
    router.get(f"{LEDGER}/api/decisions/5").respond(json={"outcome": "promoted"})
    assert run_cli("gate", "--semantic-wait", "0") == 0
    decision = decision_json(repo)
    assert "verified-revert" not in [rule["name"] for rule in decision["fired_rules"]]
    assert "not rolled_back" in decision["context"]["revert_check"]


def test_gate_needs_merge_request_variables(
    small_change: MrRepo,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("CI_MERGE_REQUEST_DIFF_BASE_SHA")
    assert run_cli("gate") == 1
    assert "CI_MERGE_REQUEST_DIFF_BASE_SHA" in caplog.text


def test_unknown_base_commit_fails_the_computation(
    small_change: MrRepo,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("CI_MERGE_REQUEST_DIFF_BASE_SHA", "f" * 40)
    assert run_cli("gate", "--no-ledger") == 1
    assert "git diff" in caplog.text


# --------------------------------------------------------------------------- building blocks


def test_count_fix_attempts(small_change: MrRepo) -> None:
    assert count_fix_attempts(small_change.base, small_change.head) == 1
    assert count_fix_attempts(small_change.head, small_change.head) == 0
    assert count_fix_attempts("--all", small_change.head) == 0
    assert count_fix_attempts("does-not-exist", small_change.head) == 0


class FakeNotes:
    def __init__(self, pages: list[list[dict] | GitLabError]) -> None:
        self.pages = pages
        self.calls = 0

    def list_mr_notes(self, project: object, iid: int) -> list[dict]:
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        if isinstance(page, GitLabError):
            raise page
        return page


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def find(notes: FakeNotes, clock: FakeClock, wait: float, sha: str = "new") -> object:
    return find_semantic_verdict(
        notes,  # type: ignore[arg-type]
        42,
        MR_IID,
        sha,
        trust=lambda n: n["author"]["id"] == MEMBER["id"],
        wait_seconds=wait,
        sleep=clock.sleep,
        clock=lambda: clock.now,
    )


def test_semantic_poll_waits_for_the_review_of_this_commit() -> None:
    old = note(1, semantic_body(0.6, "old"))
    notes = FakeNotes([[old], [old], [note(2, semantic_body(0.2, "new")), old]])
    clock = FakeClock()
    verdict = find(notes, clock, wait=300)
    assert verdict is not None and verdict.sha == "new"  # type: ignore[attr-defined]
    assert clock.sleeps == [15.0, 15.0]


def test_semantic_poll_falls_back_to_the_newest_review() -> None:
    notes = FakeNotes(
        [
            [
                note(3, "plain comment"),
                note(2, semantic_body(0.4, "older")),
                note(1, semantic_body(0.6, "oldest")),
            ]
        ]
    )
    clock = FakeClock()
    verdict = find(notes, clock, wait=40)
    assert verdict is not None and verdict.sha == "older"  # type: ignore[attr-defined]
    assert clock.sleeps == [15.0, 15.0, 10.0]


def test_semantic_poll_ignores_untrusted_and_other_mrs() -> None:
    notes = FakeNotes(
        [[note(3, semantic_body(0.0, "new"), OUTSIDER), note(2, semantic_body(0.1, "new", mr_iid=99))]]
    )
    assert find(notes, FakeClock(), wait=0) is None


def test_semantic_poll_stops_on_auth_errors_but_retries_transient_ones() -> None:
    denied = FakeNotes([GitLabError("unauthorized", status=401)])
    assert find(denied, FakeClock(), wait=300) is None and denied.calls == 1
    flaky = FakeNotes([GitLabError("bad gateway", status=502), [note(2, semantic_body(0.2, "new"))]])
    assert find(flaky, FakeClock(), wait=300) is not None and flaky.calls == 2


def test_note_author_trust(router: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    router.get(f"{PROJECT}/members/all/1").respond(json=member(30))
    router.get(f"{PROJECT}/members/all/2").respond(json=member(20))
    router.get(f"{PROJECT}/members/all/3").respond(500)
    reporter = {"id": 2, "username": "reporter"}
    broken = {"id": 3, "username": "who"}
    trust = NoteAuthorTrust(GitLabClient("https://gitlab.example.com", "pat", max_retries=0), "42", ["bot"])
    assert trust(note(1, "x", MEMBER)) and trust(note(2, "x", MEMBER))
    assert router.calls.call_count == 1  # cached per author
    assert not trust(note(3, "x", reporter))
    assert not trust(note(4, "x", broken)) and "cannot check the access level of who" in caplog.text
    assert trust(note(5, "x", {"id": 7, "username": "BOT"}))
    assert not trust({"id": 6, "body": "x"})
    assert not NoteAuthorTrust(GitLabClient("https://gitlab.example.com", "pat"), None)(note(7, "x", MEMBER))
