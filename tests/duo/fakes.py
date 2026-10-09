"""In-memory stand-in for ``riskgate.gitlab.GitLabClient`` (SPEC 5), limited to what flowctl calls."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

PROJECT = "42"
WEB = "https://gitlab.example/group/showcase"


class FakeGitLabError(RuntimeError):
    def __init__(self, status: int, body: str = "") -> None:
        super().__init__(f"GitLab API error {status}: {body}")
        self.status = status
        self.body = body


class FakeGitLab:
    def __init__(self) -> None:
        self.issues: dict[int, dict] = {}
        self.issue_notes: dict[int, list[dict]] = defaultdict(list)
        self.mrs: dict[int, dict] = {}
        self.mr_notes: dict[int, list[dict]] = defaultdict(list)
        self.pipelines: dict[int, list[dict]] = defaultdict(list)
        self.changes: dict[int, list[dict]] = {}
        self.files: dict[tuple[str, str], str] = {}  # (ref, path) -> raw content
        self.commits: dict[str, dict] = {}
        self.branches: dict[str, str] = {}  # branch -> ref it was created from
        self.branch_paths: dict[str, set[str]] = defaultdict(set)  # paths committed on each branch
        self.created_commits: list[dict] = []
        self.label_updates: list[dict] = []
        self.calls: list[str] = []
        self.failing: set[str] = set()  # method names that raise a 500
        self._next_note_id = 1
        self._next_mr_iid = 100

    # ------------------------------------------------------------------ test setup

    def add_issue(
        self,
        iid: int,
        *,
        labels: Iterable[str] = (),
        title: str = "Add a version endpoint",
        description: str = "",
        issue_type: str = "issue",
    ) -> dict:
        self.issues[iid] = {
            "iid": iid,
            "title": title,
            "description": description,
            "labels": list(labels),
            "issue_type": issue_type,
            "state": "opened",
            "web_url": f"{WEB}/-/issues/{iid}",
        }
        return self.issues[iid]

    def add_mr(
        self,
        iid: int,
        *,
        state: str = "opened",
        sha: str = "head-sha",
        labels: Iterable[str] = ("riskgate",),
        source_branch: str | None = None,
        description: str = "",
        title: str = "Add a version endpoint",
        **extra: Any,
    ) -> dict:
        self.mrs[iid] = {
            "iid": iid,
            "state": state,
            "sha": sha,
            "labels": list(labels),
            "source_branch": source_branch or f"feature-{iid}",
            "target_branch": "main",
            "description": description,
            "title": title,
            "web_url": f"{WEB}/-/merge_requests/{iid}",
            **extra,
        }
        return self.mrs[iid]

    def _call(self, name: str, project: str) -> None:
        assert project == PROJECT, f"{name} called for project {project!r}"
        self.calls.append(name)
        if name in self.failing:
            raise FakeGitLabError(500, f"{name} failed")

    def _note(self, body: str) -> dict:
        note = {"id": self._next_note_id, "body": body}
        self._next_note_id += 1
        return note

    # ------------------------------------------------------------------ issues

    def get_issue(self, project: str, iid: int) -> dict:
        self._call("get_issue", project)
        if iid not in self.issues:
            raise FakeGitLabError(404, "404 Not found")
        return dict(self.issues[iid])

    def list_issue_notes(self, project: str, iid: int) -> list[dict]:
        self._call("list_issue_notes", project)
        return [dict(note) for note in self.issue_notes[iid]]

    def create_issue_note(self, project: str, iid: int, body: str) -> dict:
        self._call("create_issue_note", project)
        note = self._note(body)
        self.issue_notes[iid].append(note)
        return note

    def list_issues(self, project: str, **params: Any) -> list[dict]:
        self._call("list_issues", project)
        wanted = set(params["labels"].split(",")) if "labels" in params else set()
        return [dict(issue) for issue in self.issues.values() if wanted <= set(issue["labels"])]

    def upsert_issue_note(self, project: str, iid: int, marker: str, body: str) -> dict:
        self._call("upsert_issue_note", project)
        for note in self.issue_notes[iid]:
            if note["body"].startswith(marker):
                note["body"] = body
                return note
        note = self._note(body)
        self.issue_notes[iid].append(note)
        return note

    # ------------------------------------------------------------------ merge requests

    def get_mr(self, project: str, iid: int) -> dict:
        self._call("get_mr", project)
        if iid not in self.mrs:
            raise FakeGitLabError(404, "404 Not found")
        return dict(self.mrs[iid])

    def list_mrs(self, project: str, **params: Any) -> list[dict]:
        self._call("list_mrs", project)
        mrs = list(self.mrs.values())
        if "state" in params:
            mrs = [mr for mr in mrs if mr["state"] == params["state"]]
        if "labels" in params:
            wanted = set(params["labels"].split(","))
            mrs = [mr for mr in mrs if wanted <= set(mr["labels"])]
        if "source_branch" in params:
            mrs = [mr for mr in mrs if mr["source_branch"] == params["source_branch"]]
        return [dict(mr) for mr in mrs]

    def get_mr_changes(self, project: str, iid: int) -> list[dict]:
        self._call("get_mr_changes", project)
        return [dict(change) for change in self.changes.get(iid, [])]

    def list_mr_notes(self, project: str, iid: int, sort: str = "desc") -> list[dict]:
        self._call("list_mr_notes", project)
        notes = [dict(note) for note in self.mr_notes[iid]]
        return list(reversed(notes)) if sort == "desc" else notes

    def create_mr_note(self, project: str, iid: int, body: str) -> dict:
        self._call("create_mr_note", project)
        note = self._note(body)
        self.mr_notes[iid].append(note)
        return note

    def update_mr_labels(
        self, project: str, iid: int, add: Iterable[str] = (), remove: Iterable[str] = ()
    ) -> dict:
        self._call("update_mr_labels", project)
        add, remove = list(add), list(remove)
        self.label_updates.append({"iid": iid, "add": add, "remove": remove})
        labels = [label for label in self.mrs[iid]["labels"] if label not in remove]
        self.mrs[iid]["labels"] = labels + [label for label in add if label not in labels]
        return dict(self.mrs[iid])

    def list_mr_pipelines(self, project: str, iid: int) -> list[dict]:
        self._call("list_mr_pipelines", project)
        return [dict(pipeline) for pipeline in self.pipelines[iid]]

    def create_mr(
        self,
        project: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        labels: Iterable[str] = (),
    ) -> dict:
        self._call("create_mr", project)
        iid = self._next_mr_iid
        self._next_mr_iid += 1
        # The head "sha" is the branch name, so file lookups at the MR head read the branch.
        mr = self.add_mr(
            iid,
            sha=source_branch,
            source_branch=source_branch,
            title=title,
            description=description,
            labels=list(labels),
        )
        mr["target_branch"] = target_branch
        self.changes[iid] = [
            {"old_path": path, "new_path": path} for path in sorted(self.branch_paths[source_branch])
        ]
        return dict(mr)

    # ------------------------------------------------------------------ repository

    def get_file(self, project: str, path: str, ref: str) -> str | None:
        self._call("get_file", project)
        return self.files.get((ref, path))

    def get_file_bytes(self, project: str, path: str, ref: str) -> bytes | None:
        self._call("get_file_bytes", project)
        content = self.files.get((ref, path))
        return None if content is None else content.encode("utf-8")

    def get_commit(self, project: str, sha: str) -> dict:
        self._call("get_commit", project)
        if sha not in self.commits:
            raise FakeGitLabError(404, "404 Commit Not Found")
        return dict(self.commits[sha])

    def create_branch(self, project: str, branch: str, ref: str) -> dict:
        self._call("create_branch", project)
        if branch in self.branches:
            raise FakeGitLabError(400, "Branch already exists")
        self.branches[branch] = ref
        for (file_ref, path), content in list(self.files.items()):
            if file_ref == ref:
                self.files[(branch, path)] = content
        return {"name": branch}

    def create_commit(
        self, project: str, branch: str, message: str, actions: list[dict], start_branch: str | None = None
    ) -> dict:
        self._call("create_commit", project)
        if branch not in self.branches:
            raise FakeGitLabError(400, "You can only create or edit files when you are on a branch")
        for action in actions:  # GitLab rejects actions that do not fit the file's current existence
            key = (branch, action["file_path"])
            if (action["action"] == "create") == (key in self.files):
                raise FakeGitLabError(400, f"cannot {action['action']} {action['file_path']}")
            if action["action"] == "delete":
                del self.files[key]
            else:
                self.files[key] = action["content"]
            self.branch_paths[branch].add(action["file_path"])
        commit = {"branch": branch, "message": message, "actions": actions, "start_branch": start_branch}
        self.created_commits.append(commit)
        return {"id": f"commit-{len(self.created_commits)}"}
