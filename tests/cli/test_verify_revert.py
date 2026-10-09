from __future__ import annotations

from typing import Any

import pytest
import respx

from riskgate.cli import revert_targets, verify_revert
from riskgate.gitlab import GitLabClient, GitLabError
from riskgate.ledger_client import LedgerClient

from .helpers import GITLAB, LEDGER, PROJECT

ORIGINAL = 12
REVERT = 20
MERGE_SHA = "m" * 40
PARENT_SHA = "p" * 40
HEAD_SHA = "h" * 40


class FakeGitLab:
    """Just the reads verify_revert makes, backed by dictionaries."""

    def __init__(self) -> None:
        self.mrs: dict[int, dict] = {
            ORIGINAL: {
                "iid": ORIGINAL,
                "state": "merged",
                "merge_commit_sha": MERGE_SHA,
                "squash_commit_sha": None,
            },
        }
        self.changes: dict[int, list[dict]] = {
            ORIGINAL: [_diff("src/app/core.py"), _diff("src/app/new.py", new_file=True)],
            REVERT: [_diff("src/app/core.py"), _diff("src/app/new.py", deleted_file=True)],
        }
        self.commits = {MERGE_SHA: {"id": MERGE_SHA, "parent_ids": [PARENT_SHA, "f" * 40]}}
        self.files: dict[tuple[str, str], bytes] = {
            ("src/app/core.py", PARENT_SHA): b"def ok():\n    return 1\n",
            ("src/app/core.py", HEAD_SHA): b"def ok():\n    return 1\n",
            ("src/app/core.py", MERGE_SHA): b"def ok():\n    return 2\n",
            ("src/app/new.py", MERGE_SHA): b"broken = True\n",
        }
        self.issues: list[dict] = []
        self.issue_queries: list[dict] = []

    def get_mr(self, project: Any, iid: int) -> dict:
        if iid not in self.mrs:
            raise GitLabError("GitLab GET merge request failed with HTTP 404", status=404)
        return self.mrs[iid]

    def get_mr_changes(self, project: Any, iid: int) -> list[dict]:
        return self.changes[iid]

    def get_commit(self, project: Any, sha: str) -> dict:
        return self.commits[sha]

    def get_file_bytes(self, project: Any, path: str, ref: str) -> bytes | None:
        return self.files.get((path, ref))

    def list_issues(self, project: Any, **params: Any) -> list[dict]:
        self.issue_queries.append(params)
        return self.issues


class FakeLedger:
    def __init__(self, records: dict[int, dict] | None = None, enabled: bool = True) -> None:
        self.records = records or {}
        self.enabled = enabled

    def get_decision(self, mr_iid: int) -> dict | None:
        return self.records.get(mr_iid)


def _diff(
    path: str, *, old_path: str | None = None, new_file: bool = False, deleted_file: bool = False
) -> dict:
    return {
        "old_path": old_path or path,
        "new_path": path,
        "new_file": new_file,
        "deleted_file": deleted_file,
    }


def _revert_mr(description: str = f"RiskGate-Revert-Of: !{ORIGINAL}\n\nRelates to #30") -> dict:
    return {"iid": REVERT, "description": description, "sha": HEAD_SHA}


def _rolled_back() -> FakeLedger:
    return FakeLedger({ORIGINAL: {"outcome": "rolled_back"}})


def check(gitlab: FakeGitLab, ledger: Any = None, mr: dict | None = None, **kwargs: Any) -> tuple[bool, str]:
    return verify_revert(gitlab, 42, mr or _revert_mr(), ledger=ledger, **kwargs)  # type: ignore[arg-type]


def test_a_true_revert_is_verified() -> None:
    verified, reason = check(FakeGitLab(), _rolled_back())
    assert verified, reason
    assert "verified revert of !12" in reason and "rolled_back" in reason and "2 files" in reason


def test_fake_revert_with_an_extra_file_is_rejected() -> None:
    gitlab = FakeGitLab()
    gitlab.changes[REVERT].append(_diff("src/app/backdoor.py", new_file=True))
    verified, reason = check(gitlab, _rolled_back())
    assert not verified
    assert "not a pure revert" in reason and "src/app/backdoor.py" in reason


def test_revert_missing_a_file_is_rejected() -> None:
    gitlab = FakeGitLab()
    gitlab.changes[REVERT] = gitlab.changes[REVERT][:1]
    verified, reason = check(gitlab, _rolled_back())
    assert not verified and "does not touch src/app/new.py" in reason


def test_content_mismatch_is_rejected() -> None:
    gitlab = FakeGitLab()
    gitlab.files[("src/app/core.py", HEAD_SHA)] = b"def ok():\n    return 1  # plus a sneaky edit\n"
    verified, reason = check(gitlab, _rolled_back())
    assert not verified and reason == "src/app/core.py differs from its content before !12"


def test_a_file_added_by_the_original_must_be_deleted() -> None:
    gitlab = FakeGitLab()
    gitlab.files[("src/app/new.py", HEAD_SHA)] = b"broken = True\n"
    verified, reason = check(gitlab, _rolled_back())
    assert not verified and "did not exist before !12" in reason


def test_a_file_deleted_by_the_original_must_be_restored() -> None:
    gitlab = FakeGitLab()
    gitlab.changes[ORIGINAL].append(_diff("src/app/old.py", deleted_file=True))
    gitlab.changes[REVERT].append(_diff("src/app/old.py", new_file=True))
    gitlab.files[("src/app/old.py", PARENT_SHA)] = b"legacy\n"
    verified, reason = check(gitlab, _rolled_back())
    assert not verified and "existed before !12" in reason
    gitlab.files[("src/app/old.py", HEAD_SHA)] = b"legacy\n"
    assert check(gitlab, _rolled_back())[0]


def test_original_not_rolled_back_is_rejected() -> None:
    verified, reason = check(FakeGitLab(), FakeLedger({ORIGINAL: {"outcome": "promoted"}}))
    assert not verified
    assert reason == "the Ledger outcome of !12 is promoted, not rolled_back"


def test_without_a_ledger_record_an_incident_issue_is_the_evidence() -> None:
    gitlab = FakeGitLab()
    gitlab.issues = [{"iid": 30, "description": "RiskGate rolled back the production canary of !12."}]
    verified, reason = check(gitlab, FakeLedger(enabled=False))
    assert verified and "incident #30" in reason
    assert gitlab.issue_queries == [{"labels": "riskgate-incident", "state": "all"}]
    assert check(gitlab, FakeLedger({}))[0]  # the Ledger has no record of !12
    assert check(gitlab, None)[0]


def test_incident_must_mention_exactly_that_mr() -> None:
    gitlab = FakeGitLab()
    gitlab.issues = [{"iid": 30, "description": "canary of !123 and group/other!12 rolled back"}]
    verified, reason = check(gitlab, None)
    assert not verified and "no evidence that !12 was rolled back" in reason


def test_original_must_be_merged_with_a_known_commit() -> None:
    gitlab = FakeGitLab()
    gitlab.mrs[ORIGINAL]["state"] = "opened"
    assert check(gitlab, _rolled_back()) == (False, "!12 is not merged (state: opened)")
    gitlab.mrs[ORIGINAL].update(state="merged", merge_commit_sha=None, squash_commit_sha=None)
    assert check(gitlab, _rolled_back()) == (False, "the merge commit of !12 is unknown")


def test_squash_commit_is_used_without_a_merge_commit() -> None:
    gitlab = FakeGitLab()
    gitlab.mrs[ORIGINAL].update(merge_commit_sha=None, squash_commit_sha="s" * 40)
    gitlab.commits["s" * 40] = {"parent_ids": [PARENT_SHA]}
    assert check(gitlab, _rolled_back())[0]


def test_renames_are_compared_by_both_paths() -> None:
    gitlab = FakeGitLab()
    gitlab.changes[ORIGINAL] = [_diff("src/app/b.py", old_path="src/app/a.py")]
    gitlab.changes[REVERT] = [_diff("src/app/a.py", old_path="src/app/b.py")]
    gitlab.files.update({("src/app/a.py", PARENT_SHA): b"x\n", ("src/app/a.py", HEAD_SHA): b"x\n"})
    assert check(gitlab, _rolled_back())[0]


@pytest.mark.parametrize(
    ("description", "reason"),
    [
        ("Reverts the change", "has no 'RiskGate-Revert-Of: !N' trailer"),
        ("RiskGate-Revert-Of: !12\nRiskGate-Revert-Of: !13", "names several reverted MRs (!12, !13)"),
        (f"RiskGate-Revert-Of: !{REVERT}", "an MR cannot revert itself"),
        ("Please see RiskGate-Revert-Of: !12 inline", "has no 'RiskGate-Revert-Of: !N' trailer"),
    ],
)
def test_trailer_problems(description: str, reason: str) -> None:
    verified, why = check(FakeGitLab(), _rolled_back(), _revert_mr(description))
    assert not verified and reason in why


def test_unknown_head_commit_is_rejected() -> None:
    mr = _revert_mr()
    mr["sha"] = None
    assert check(FakeGitLab(), _rolled_back(), mr) == (False, "the revert MR's iid or head commit is unknown")


def test_head_sha_overrides_the_mr_sha() -> None:
    gitlab = FakeGitLab()
    other = "o" * 40
    gitlab.files.update({("src/app/core.py", other): gitlab.files[("src/app/core.py", PARENT_SHA)]})
    assert check(gitlab, _rolled_back(), head_sha=other)[0]
    gitlab.files[("src/app/core.py", other)] = b"changed\n"
    assert not check(gitlab, _rolled_back(), head_sha=other)[0]


def test_api_errors_mean_unverified() -> None:
    gitlab = FakeGitLab()
    del gitlab.mrs[ORIGINAL]
    verified, reason = check(gitlab, _rolled_back())
    assert not verified and reason.startswith("cannot verify the revert of !12")


def test_too_many_or_no_files_is_rejected() -> None:
    gitlab = FakeGitLab()
    gitlab.changes[ORIGINAL] = []
    gitlab.changes[REVERT] = []
    assert check(gitlab, _rolled_back()) == (False, "!12 changed 0 files; expected 1 to 200")


def test_revert_targets_parses_trailer_lines_only() -> None:
    assert revert_targets("Revert\n\n  riskgate-revert-of: !7\nRelates to #3") == {7}
    assert revert_targets(None) == set()


def test_through_the_real_clients() -> None:
    with respx.mock(assert_all_called=True) as router:
        router.get(f"{PROJECT}/merge_requests/{ORIGINAL}").respond(
            json={"iid": ORIGINAL, "state": "merged", "merge_commit_sha": MERGE_SHA}
        )
        router.get(f"{LEDGER}/api/decisions/{ORIGINAL}").respond(json={"outcome": "rolled_back"})
        router.get(f"{PROJECT}/merge_requests/{REVERT}/diffs").respond(json=[_diff("app.py")])
        router.get(f"{PROJECT}/merge_requests/{ORIGINAL}/diffs").respond(json=[_diff("app.py")])
        router.get(f"{PROJECT}/repository/commits/{MERGE_SHA}").respond(json={"parent_ids": [PARENT_SHA]})
        files = router.get(f"{PROJECT}/repository/files/app.py/raw").respond(content=b"v1\n")
        verified, reason = verify_revert(
            GitLabClient(GITLAB, "pat"), 42, _revert_mr(), ledger=LedgerClient(LEDGER, "jwt")
        )
    assert verified, reason
    assert sorted(call.request.url.params["ref"] for call in files.calls) == [HEAD_SHA, PARENT_SHA]


def test_merge_commit_without_parent_is_rejected() -> None:
    gitlab = FakeGitLab()
    gitlab.commits[MERGE_SHA] = {"parent_ids": []}
    verified, reason = check(gitlab, _rolled_back())
    assert not verified and "has no parent" in reason
