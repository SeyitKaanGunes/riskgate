from __future__ import annotations

import json
from collections.abc import Iterator

import httpx
import pytest
import respx

from riskgate.gitlab import GitLabClient, GitLabError, first_note_with_marker, note_has_marker

from .helpers import API, GITLAB, PROJECT

MARKER = "<!-- riskgate:report v1 -->"


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as mock:
        yield mock


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def client(sleeps: list[float]) -> Iterator[GitLabClient]:
    with GitLabClient(GITLAB, "pat-token", sleep=sleeps.append) as gitlab:
        yield gitlab


def body(route: respx.Route) -> dict:
    return json.loads(route.calls.last.request.content)


# --------------------------------------------------------------------------- tokens and construction


@pytest.mark.parametrize(
    ("kind", "header", "value"),
    [
        ("private", "PRIVATE-TOKEN", "s3cret"),
        ("bearer", "Authorization", "Bearer s3cret"),
        ("job", "JOB-TOKEN", "s3cret"),
    ],
)
def test_token_kind_selects_the_header(router: respx.MockRouter, kind: str, header: str, value: str) -> None:
    route = router.get(f"{PROJECT}/merge_requests/1").respond(json={"iid": 1})
    GitLabClient(GITLAB, "s3cret", kind).get_mr(42, 1)  # type: ignore[arg-type]
    headers = route.calls.last.request.headers
    assert headers[header] == value
    others = {"PRIVATE-TOKEN", "JOB-TOKEN", "Authorization"} - {header}
    assert all(name not in headers for name in others)


def test_no_token_sends_no_credentials(router: respx.MockRouter) -> None:
    route = router.get(f"{PROJECT}/merge_requests/1").respond(json={"iid": 1})
    GitLabClient(GITLAB, None).get_mr(42, 1)
    headers = route.calls.last.request.headers
    assert "PRIVATE-TOKEN" not in headers and "Authorization" not in headers and "JOB-TOKEN" not in headers


def test_unknown_token_kind_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown token kind"):
        GitLabClient(GITLAB, "x", "oauth")  # type: ignore[arg-type]


def test_from_ci_env_prefers_the_pat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RISKGATE_GITLAB_TOKEN", "pat")
    monkeypatch.setenv("CI_JOB_TOKEN", "job")
    monkeypatch.setenv("CI_SERVER_URL", "https://gitlab.self.example/")
    client = GitLabClient.from_ci_env()
    assert (client.token, client.token_kind, client.base_url) == (
        "pat",
        "private",
        "https://gitlab.self.example",
    )
    assert client.can_write
    job_client = GitLabClient.from_ci_env("job")
    assert (job_client.token, job_client.token_kind, job_client.can_write) == ("job", "job", False)


def test_from_ci_env_falls_back_to_the_job_token_and_default_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI_JOB_TOKEN", "job")
    client = GitLabClient.from_ci_env()
    assert (client.token_kind, client.base_url, client.can_write) == ("job", "https://gitlab.com", False)
    monkeypatch.delenv("CI_JOB_TOKEN")
    monkeypatch.setenv("RISKGATE_GITLAB_TOKEN", "pat")
    assert GitLabClient.from_ci_env("job").token_kind == "private"


def test_from_ci_env_without_tokens_cannot_write(monkeypatch: pytest.MonkeyPatch) -> None:
    client = GitLabClient.from_ci_env(default_base_url="https://other.example")
    assert client.token is None and not client.can_write and client.base_url == "https://other.example"


def test_dry_run_from_env_disables_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RISKGATE_GITLAB_TOKEN", "pat")
    monkeypatch.setenv("RISKGATE_DRY_RUN", "1")
    client = GitLabClient.from_ci_env()
    assert client.dry_run and not client.can_write
    assert not GitLabClient.from_ci_env(dry_run=False).dry_run


def test_from_flow_env_uses_a_bearer_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITLAB_TOKEN", "oauth")
    client = GitLabClient.from_flow_env()
    assert (client.token, client.token_kind, client.base_url, client.can_write) == (
        "oauth",
        "bearer",
        "https://gitlab.com",
        True,
    )
    monkeypatch.setenv("GITLAB_BASE_URL", GITLAB)
    assert GitLabClient.from_flow_env().base_url == GITLAB


# --------------------------------------------------------------------------- paths and reads


def test_project_paths_are_url_encoded(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.get(f"{API}/projects/group%2Fsub%2Fapp/merge_requests/3").respond(json={"iid": 3})
    assert client.get_mr("group/sub/app", 3) == {"iid": 3}
    assert route.calls.last.request.url.raw_path == b"/api/v4/projects/group%2Fsub%2Fapp/merge_requests/3"


def test_get_file_encodes_the_path_and_returns_none_on_404(
    router: respx.MockRouter, client: GitLabClient
) -> None:
    route = router.get(f"{PROJECT}/repository/files/src%2Fmy%20app.py/raw").respond(content=b"print('hi')\n")
    assert client.get_file(42, "src/my app.py", "abc~1") == "print('hi')\n"
    assert route.calls.last.request.url.params["ref"] == "abc~1"
    router.get(f"{PROJECT}/repository/files/missing.py/raw").respond(
        404, json={"message": "404 File Not Found"}
    )
    assert client.get_file(42, "missing.py", "main") is None
    assert client.get_file_bytes(42, "missing.py", "main") is None


def test_get_file_bytes_returns_raw_bytes(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/repository/files/logo.png/raw").respond(content=b"\x89PNG\r\n")
    assert client.get_file_bytes(42, "logo.png", "main") == b"\x89PNG\r\n"


def test_pagination_follows_x_next_page(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.get(f"{PROJECT}/merge_requests/7/diffs")
    route.side_effect = [
        httpx.Response(200, json=[{"new_path": "a"}], headers={"X-Next-Page": "2"}),
        httpx.Response(200, json=[{"new_path": "b"}], headers={"X-Next-Page": ""}),
    ]
    assert [d["new_path"] for d in client.get_mr_changes(42, 7)] == ["a", "b"]
    pages = [call.request.url.params["page"] for call in route.calls]
    assert pages == ["1", "2"]
    assert route.calls.last.request.url.params["per_page"] == "100"


def test_notes_pagination_stops_after_five_pages(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.get(f"{PROJECT}/merge_requests/7/notes").mock(
        side_effect=lambda request: httpx.Response(
            200,
            json=[{"id": int(request.url.params["page"])}],
            headers={"X-Next-Page": str(int(request.url.params["page"]) + 1)},
        )
    )
    notes = client.list_mr_notes(42, 7)
    assert [n["id"] for n in notes] == [1, 2, 3, 4, 5]
    assert route.call_count == 5
    assert route.calls.last.request.url.params["sort"] == "desc"


def test_a_non_list_page_is_an_error(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/repository/tags").respond(json={"message": "nope"})
    with pytest.raises(GitLabError, match="expected a list"):
        client.list_tags(42)


def test_reads_with_query_parameters(router: respx.MockRouter, client: GitLabClient) -> None:
    tags = router.get(f"{PROJECT}/repository/tags").respond(json=[{"name": "v1.0.0"}])
    assert client.list_tags(42, search="^v") == [{"name": "v1.0.0"}]
    assert tags.calls.last.request.url.params["search"] == "^v"
    issues = router.get(f"{PROJECT}/issues").respond(json=[{"iid": 5}])
    assert client.list_issues(42, labels="riskgate-incident", state="all") == [{"iid": 5}]
    assert issues.calls.last.request.url.params["labels"] == "riskgate-incident"
    mrs = router.get(f"{PROJECT}/merge_requests").respond(json=[{"iid": 1}])
    assert client.list_mrs(42, state="opened") == [{"iid": 1}]
    assert mrs.calls.last.request.url.params["state"] == "opened"
    router.get(f"{PROJECT}/repository/commits/{'a' * 40}/merge_requests").respond(json=[{"iid": 9}])
    assert client.mrs_for_commit(42, "a" * 40) == [{"iid": 9}]
    router.get(f"{PROJECT}/repository/commits/abc").respond(json={"parent_ids": ["p"]})
    assert client.get_commit(42, "abc") == {"parent_ids": ["p"]}
    router.get(f"{PROJECT}/merge_requests/7/pipelines").respond(json=[{"id": 3}])
    assert client.list_mr_pipelines(42, 7) == [{"id": 3}]
    router.get(f"{PROJECT}/issues/3").respond(json={"iid": 3})
    assert client.get_issue(42, 3) == {"iid": 3}
    router.get(f"{PROJECT}/issues/3/notes").respond(json=[{"id": 1}])
    assert client.list_issue_notes(42, 3) == [{"id": 1}]


def test_get_member_returns_none_for_non_members(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/members/all/1").respond(json={"id": 1, "access_level": 30})
    router.get(f"{PROJECT}/members/all/2").respond(404, json={"message": "404 Not found"})
    assert client.get_member(42, 1) == {"id": 1, "access_level": 30}
    assert client.get_member(42, 2) is None


def test_invalid_json_is_a_gitlab_error(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/merge_requests/1").respond(text="<html>")
    with pytest.raises(GitLabError, match="invalid JSON"):
        client.get_mr(42, 1)


# --------------------------------------------------------------------------- errors and retries


def test_http_errors_carry_status_and_body(router: respx.MockRouter, client: GitLabClient) -> None:
    router.put(f"{PROJECT}/merge_requests/1/merge").respond(409, json={"message": "SHA does not match HEAD"})
    with pytest.raises(GitLabError) as caught:
        client.set_auto_merge(42, 1, "abc")
    assert caught.value.status == 409
    assert "SHA does not match HEAD" in caught.value.body
    assert "HTTP 409" in str(caught.value) and "pat-token" not in str(caught.value)


def test_429_is_retried_with_retry_after(
    router: respx.MockRouter, client: GitLabClient, sleeps: list[float]
) -> None:
    route = router.post(f"{PROJECT}/merge_requests/1/notes")
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(201, json={"id": 5}),
    ]
    assert client.create_mr_note(42, 1, "hello") == {"id": 5}
    assert route.call_count == 2
    assert sleeps == [7.0]


def test_retry_after_is_capped(router: respx.MockRouter, client: GitLabClient, sleeps: list[float]) -> None:
    route = router.get(f"{PROJECT}/merge_requests/1")
    route.side_effect = [httpx.Response(429, headers={"Retry-After": "3600"}), httpx.Response(200, json={})]
    client.get_mr(42, 1)
    assert sleeps == [30.0]


def test_idempotent_requests_retry_5xx_with_backoff_then_fail(
    router: respx.MockRouter, client: GitLabClient, sleeps: list[float]
) -> None:
    route = router.get(f"{PROJECT}/merge_requests/1").respond(503, text="unavailable")
    with pytest.raises(GitLabError) as caught:
        client.get_mr(42, 1)
    assert caught.value.status == 503
    assert route.call_count == 4  # first try plus 3 retries
    assert sleeps == [1.0, 2.0, 4.0]


def test_post_is_not_retried_on_5xx(
    router: respx.MockRouter, client: GitLabClient, sleeps: list[float]
) -> None:
    route = router.post(f"{PROJECT}/merge_requests/1/notes").respond(500)
    with pytest.raises(GitLabError):
        client.create_mr_note(42, 1, "hello")
    assert route.call_count == 1 and sleeps == []


def test_connection_errors_are_retried_even_for_post(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.post(f"{PROJECT}/issues")
    route.side_effect = [httpx.ConnectError("refused"), httpx.Response(201, json={"iid": 3})]
    assert client.create_issue(42, "t", "d") == {"iid": 3}
    assert route.call_count == 2


def test_read_timeouts_are_retried_for_get_only(router: respx.MockRouter, client: GitLabClient) -> None:
    get = router.get(f"{PROJECT}/merge_requests/1")
    get.side_effect = [httpx.ReadTimeout("slow"), httpx.Response(200, json={"iid": 1})]
    assert client.get_mr(42, 1) == {"iid": 1}
    post = router.post(f"{PROJECT}/merge_requests/1/notes").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(GitLabError, match="ReadTimeout") as caught:
        client.create_mr_note(42, 1, "x")
    assert caught.value.status == 0 and post.call_count == 1


# --------------------------------------------------------------------------- writes


def test_update_mr_labels_sends_add_and_remove(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.put(f"{PROJECT}/merge_requests/7").respond(json={"labels": ["riskgate::assisted"]})
    client.update_mr_labels(
        42, 7, add=["riskgate::assisted"], remove=["riskgate::hands-off", "riskgate::supervised"]
    )
    assert body(route) == {
        "add_labels": "riskgate::assisted",
        "remove_labels": "riskgate::hands-off,riskgate::supervised",
    }
    assert client.update_mr_labels(42, 7) == {}
    assert route.call_count == 1


def test_update_issue_labels(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.put(f"{PROJECT}/issues/3").respond(json={})
    client.update_issue_labels(42, 3, remove=["riskgate"])
    assert body(route) == {"remove_labels": "riskgate"}


def test_set_auto_merge_pins_the_sha(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.put(f"{PROJECT}/merge_requests/7/merge").respond(json={"state": "opened"})
    client.set_auto_merge(42, 7, "abc123")
    assert body(route) == {"auto_merge": True, "sha": "abc123"}


def test_creation_payloads(router: respx.MockRouter, client: GitLabClient) -> None:
    mr = router.post(f"{PROJECT}/merge_requests").respond(201, json={"iid": 8})
    client.create_mr(
        42,
        "riskgate/revert-7",
        "main",
        "Revert",
        "RiskGate-Revert-Of: !7",
        labels=("riskgate", "riskgate-revert"),
    )
    assert body(mr) == {
        "source_branch": "riskgate/revert-7",
        "target_branch": "main",
        "title": "Revert",
        "description": "RiskGate-Revert-Of: !7",
        "labels": "riskgate,riskgate-revert",
    }
    issue = router.post(f"{PROJECT}/issues").respond(201, json={"iid": 4})
    client.create_issue(42, "Incident", "body", labels=("riskgate-incident",), issue_type="incident")
    assert body(issue) == {
        "title": "Incident",
        "description": "body",
        "issue_type": "incident",
        "labels": "riskgate-incident",
    }
    commit = router.post(f"{PROJECT}/repository/commits").respond(201, json={"id": "c"})
    actions = [{"action": "update", "file_path": "a.py", "content": "x"}]
    client.create_commit(42, "b", "msg", actions, start_branch="main")
    assert body(commit) == {
        "branch": "b",
        "commit_message": "msg",
        "actions": actions,
        "start_branch": "main",
    }
    branch = router.post(f"{PROJECT}/repository/branches").respond(201, json={"name": "b"})
    client.create_branch(42, "b", "main")
    assert body(branch) == {"branch": "b", "ref": "main"}
    note = router.post(f"{PROJECT}/issues/4/notes").respond(201, json={"id": 1})
    client.create_issue_note(42, 4, "evidence")
    assert body(note) == {"body": "evidence"}


def test_upsert_edits_the_marked_note(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/merge_requests/7/notes").respond(
        json=[
            {"id": 3, "body": "unrelated", "system": False},
            {"id": 2, "body": f"\n{MARKER}\nold", "system": False},
            {"id": 1, "body": f"{MARKER}\nolder", "system": False},
        ]
    )
    update = router.put(f"{PROJECT}/merge_requests/7/notes/2").respond(json={"id": 2})
    assert client.upsert_mr_note(42, 7, MARKER, f"{MARKER}\nnew") == {"id": 2}
    assert body(update) == {"body": f"{MARKER}\nnew"}


def test_upsert_creates_when_no_note_is_marked(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/merge_requests/7/notes").respond(
        json=[{"id": 9, "body": f"{MARKER} added by GitLab", "system": True}]
    )
    create = router.post(f"{PROJECT}/merge_requests/7/notes").respond(201, json={"id": 10})
    assert client.upsert_mr_note(42, 7, MARKER, "body") == {"id": 10}
    assert create.call_count == 1


def test_upsert_posts_a_new_note_when_the_marked_one_is_not_ours(
    router: respx.MockRouter, client: GitLabClient
) -> None:
    router.get(f"{PROJECT}/issues/3/notes").respond(json=[{"id": 2, "body": MARKER}])
    router.put(f"{PROJECT}/issues/3/notes/2").respond(403, json={"message": "403 Forbidden"})
    create = router.post(f"{PROJECT}/issues/3/notes").respond(201, json={"id": 11})
    assert client.upsert_issue_note(42, 3, MARKER, "body") == {"id": 11}
    assert create.call_count == 1


def test_upsert_propagates_other_errors(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/issues/3/notes").respond(json=[{"id": 2, "body": MARKER}])
    router.put(f"{PROJECT}/issues/3/notes/2").respond(422, json={"message": "invalid"})
    with pytest.raises(GitLabError):
        client.upsert_issue_note(42, 3, MARKER, "body")


def test_dry_run_writes_are_logged_not_sent(
    router: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="riskgate")
    client = GitLabClient(GITLAB, "pat-token", dry_run=True)
    assert client.create_mr_note(42, 7, "hello") == {"dry_run": True}
    assert client.set_auto_merge(42, 7, "abc") == {"dry_run": True}
    assert client.start_flow(42, 5, "{}") == {"dry_run": True}
    assert not router.calls
    assert "dry run: would PUT /projects/42/merge_requests/7/merge" in caplog.text


def test_empty_write_response_is_an_empty_dict(router: respx.MockRouter, client: GitLabClient) -> None:
    router.put(f"{PROJECT}/merge_requests/7/merge").respond(204)
    assert client.set_auto_merge(42, 7, "abc") == {}


# --------------------------------------------------------------------------- artifacts, flows, GraphQL


def test_download_artifact_encodes_ref_and_path(router: respx.MockRouter) -> None:
    route = router.get(f"{PROJECT}/jobs/artifacts/feature%2Fx/raw/reports/coverage.xml").respond(
        content=b"<xml/>"
    )
    client = GitLabClient(GITLAB, "job-token", "job")
    assert client.download_artifact(42, "feature/x", "sbom:image", "reports/coverage.xml") == b"<xml/>"
    request = route.calls.last.request
    assert request.url.params["job"] == "sbom:image"
    assert request.headers["JOB-TOKEN"] == "job-token"


def test_download_artifact_returns_none_on_404(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/jobs/artifacts/main/raw/coverage.xml").respond(404)
    assert client.download_artifact(42, "main", "test", "coverage.xml") is None


def test_redirects_never_carry_credentials_off_the_gitlab_origin(router: respx.MockRouter) -> None:
    router.get(f"{PROJECT}/jobs/artifacts/main/raw/coverage.xml").respond(
        302, headers={"Location": "https://storage.example.net/bucket/blob?sig=1"}
    )
    storage = router.get("https://storage.example.net/bucket/blob").respond(content=b"data")
    client = GitLabClient(GITLAB, "job-token", "job")
    assert client.download_artifact(42, "main", "test", "coverage.xml") == b"data"
    assert "JOB-TOKEN" not in storage.calls.last.request.headers


def test_same_origin_redirects_keep_credentials(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/jobs/artifacts/main/raw/coverage.xml").respond(
        302, headers={"Location": "/redirected"}
    )
    target = router.get(f"{GITLAB}/redirected").respond(content=b"ok")
    assert client.download_artifact(42, "main", "test", "coverage.xml") == b"ok"
    assert target.calls.last.request.headers["PRIVATE-TOKEN"] == "pat-token"


def test_start_flow_payload(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.post(f"{API}/ai/duo_workflows/workflows").respond(201, json={"id": 77})
    goal = json.dumps({"kind": "riskgate-incident"})
    context = [{"Category": "incident", "Content": "x"}]
    assert client.start_flow(42, "12", goal, additional_context=context) == {"id": 77}
    assert body(route) == {
        "project_id": "42",
        "ai_catalog_item_consumer_id": 12,
        "goal": goal,
        "start_workflow": True,
        "additional_context": context,
    }


def test_graphql_returns_data_and_raises_on_errors(router: respx.MockRouter, client: GitLabClient) -> None:
    route = router.post(f"{GITLAB}/api/graphql")
    route.side_effect = [
        httpx.Response(200, json={"data": {"project": {"id": "gid://gitlab/Project/42"}}}),
        httpx.Response(200, json={"errors": [{"message": "Field 'x' doesn't exist"}]}),
    ]
    assert client.graphql("{ project { id } }", {"a": 1}) == {"project": {"id": "gid://gitlab/Project/42"}}
    assert body(route) == {"query": "{ project { id } }", "variables": {"a": 1}}
    with pytest.raises(GitLabError, match="Field 'x' doesn't exist"):
        client.graphql("{ x }")


# --------------------------------------------------------------------------- note helpers


def test_note_marker_helpers() -> None:
    notes = [
        {"id": 1, "body": f"{MARKER} system", "system": True},
        {"id": 2, "body": "no marker"},
        {"id": 3, "body": f"﻿  {MARKER}\nreport"},
        {"id": 4, "body": None},
    ]
    assert not note_has_marker(notes[0], MARKER)
    assert note_has_marker(notes[2], MARKER)
    assert not note_has_marker(notes[3], MARKER)
    assert first_note_with_marker(notes, MARKER) == notes[2]
    assert first_note_with_marker(notes[:2], MARKER) is None


def test_a_non_object_response_is_an_error(router: respx.MockRouter, client: GitLabClient) -> None:
    router.get(f"{PROJECT}/merge_requests/1").respond(json=[1, 2])
    with pytest.raises(GitLabError, match="expected an object"):
        client.get_mr(42, 1)
    assert client.update_issue_labels(42, 1) == {}
