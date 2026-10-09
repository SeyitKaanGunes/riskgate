"""GitLab REST and GraphQL client used by the RiskGate CLI and the flow helpers.

Retries 429 and transient 5xx responses with exponential backoff (5xx and timeouts only for idempotent
methods, so a note is never posted twice), follows ``X-Next-Page`` pagination, URL-encodes project and
file paths, and only sends credentials to the GitLab origin (redirects to object storage get none).
In dry-run mode every write is logged and returns ``{"dry_run": True}``.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx

from riskgate import __version__

TokenKind = Literal["private", "bearer", "job"]
Project = int | str

DEFAULT_BASE_URL = "https://gitlab.com"
PER_PAGE = 100
DEFAULT_MAX_PAGES = 20
NOTES_MAX_PAGES = 5
MAX_RETRIES = 3
MAX_REDIRECTS = 3
MAX_RETRY_AFTER_SECONDS = 30.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "PUT", "DELETE"})
# Credential header per token kind; job tokens cannot post notes, set labels or merge.
AUTH_HEADERS: dict[str, str] = {"private": "PRIVATE-TOKEN", "bearer": "Authorization", "job": "JOB-TOKEN"}
WRITE_TOKEN_KINDS = frozenset({"private", "bearer"})
# Connection failures happen before the request reaches GitLab, so even a POST is safe to resend.
_UNSENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)
_ERROR_BODY_CHARS = 2000
_MESSAGE_BODY_CHARS = 300

log = logging.getLogger(__name__)


class GitLabError(RuntimeError):
    """A GitLab API call failed. ``status`` is 0 when no HTTP response was received."""

    def __init__(self, message: str, *, status: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def env_flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes"}


def dry_run_from_env() -> bool:
    """``RISKGATE_DRY_RUN=1`` means no GitLab writes and no cloud calls."""
    return env_flag(os.environ.get("RISKGATE_DRY_RUN"))


def encode_project(project: Project) -> str:
    """A numeric id as is, a ``group/project`` path URL-encoded (``group%2Fproject``)."""
    return quote(str(project).strip(), safe="")


def note_has_marker(note: Mapping[str, Any], marker: str) -> bool:
    """True for a user note whose body starts with ``marker`` (leading whitespace is ignored)."""
    if note.get("system"):
        return False
    body = note.get("body")
    return isinstance(body, str) and body.lstrip("﻿ \t\r\n").startswith(marker)


def first_note_with_marker(notes: Iterable[Mapping[str, Any]], marker: str) -> dict | None:
    return next((dict(note) for note in notes if note_has_marker(note, marker)), None)


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


def _labels(labels: Iterable[str]) -> str:
    return ",".join(label.strip() for label in labels if label.strip())


def _describe(payload: Mapping[str, Any] | None) -> str:
    """A short, log-safe summary of a request body (note bodies can be long)."""
    if not payload:
        return ""
    parts = []
    for key, value in payload.items():
        text = value if isinstance(value, str) else repr(value)
        parts.append(f"{key}={text[:80]}{'...' if len(text) > 80 else ''}")
    return " ".join(parts)


class GitLabClient:
    def __init__(
        self,
        base_url: str,
        token: str | None,
        token_kind: TokenKind = "private",  # noqa: S107 - a token kind, not a credential
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        dry_run: bool = False,
        *,
        max_retries: int = MAX_RETRIES,
        backoff_seconds: float = 1.0,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        if token_kind not in AUTH_HEADERS:
            raise ValueError(f"unknown token kind {token_kind!r}; expected private, bearer or job")
        self.base_url = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.token = token or None
        self.token_kind: TokenKind = token_kind
        self.dry_run = dry_run
        self._api = f"{self.base_url}/api/v4"
        self._origin = _origin(self.base_url)
        self._max_retries = max(max_retries, 0)
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep or time.sleep
        self._http = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": f"riskgate/{__version__}"},
        )

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_ci_env(
        cls,
        prefer: Literal["pat", "job"] = "pat",
        *,
        dry_run: bool | None = None,
        default_base_url: str = DEFAULT_BASE_URL,
    ) -> GitLabClient:
        """``RISKGATE_GITLAB_TOKEN`` (a PAT) or ``CI_JOB_TOKEN``, in the preferred order; base ``CI_SERVER_URL``."""
        pat = os.environ.get("RISKGATE_GITLAB_TOKEN", "").strip()
        job = os.environ.get("CI_JOB_TOKEN", "").strip()
        candidates: list[tuple[str, TokenKind]] = [(pat, "private"), (job, "job")]
        if prefer == "job":
            candidates.reverse()
        token, kind = next(((value, kind) for value, kind in candidates if value), (None, "private"))
        base_url = os.environ.get("CI_SERVER_URL", "").strip() or default_base_url
        return cls(base_url, token, kind, dry_run=dry_run_from_env() if dry_run is None else dry_run)

    @classmethod
    def from_flow_env(cls) -> GitLabClient:
        """Inside a Duo flow job: ``GITLAB_TOKEN`` as a Bearer token, base ``GITLAB_BASE_URL``."""
        token = os.environ.get("GITLAB_TOKEN", "").strip() or None
        base_url = os.environ.get("GITLAB_BASE_URL", "").strip() or DEFAULT_BASE_URL
        return cls(base_url, token, "bearer", dry_run=dry_run_from_env())

    @property
    def can_write(self) -> bool:
        """Job tokens cannot post notes, set labels or merge; dry runs never write."""
        return self.token is not None and self.token_kind in WRITE_TOKEN_KINDS and not self.dry_run

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GitLabClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ merge requests

    def get_mr(self, project: Project, iid: int) -> dict:
        return self._get_object(self._mr(project, iid))

    def list_mr_notes(self, project: Project, iid: int, sort: str = "desc") -> list[dict]:
        return self._paginate(
            f"{self._mr(project, iid)}/notes",
            {"sort": sort, "order_by": "created_at"},
            max_pages=NOTES_MAX_PAGES,
        )

    def create_mr_note(self, project: Project, iid: int, body: str) -> dict:
        return self._write("POST", f"{self._mr(project, iid)}/notes", {"body": body})

    def update_mr_note(self, project: Project, iid: int, note_id: int, body: str) -> dict:
        return self._write("PUT", f"{self._mr(project, iid)}/notes/{int(note_id)}", {"body": body})

    def upsert_mr_note(self, project: Project, iid: int, marker: str, body: str) -> dict:
        """Edit the newest note that starts with ``marker``, or create one."""
        existing = first_note_with_marker(self.list_mr_notes(project, iid), marker)
        return self._upsert(
            existing,
            lambda note_id: self.update_mr_note(project, iid, note_id, body),
            lambda: self.create_mr_note(project, iid, body),
        )

    def update_mr_labels(
        self, project: Project, iid: int, add: Iterable[str] = (), remove: Iterable[str] = ()
    ) -> dict:
        payload = {
            key: value
            for key, value in (("add_labels", _labels(add)), ("remove_labels", _labels(remove)))
            if value
        }
        if not payload:
            return {}
        return self._write("PUT", self._mr(project, iid), payload)

    def set_auto_merge(self, project: Project, iid: int, sha: str) -> dict:
        """Merge when every merge check passes; ``sha`` must still be the source branch head."""
        return self._write("PUT", f"{self._mr(project, iid)}/merge", {"auto_merge": True, "sha": sha})

    def get_mr_changes(self, project: Project, iid: int) -> list[dict]:
        return self._paginate(f"{self._mr(project, iid)}/diffs")

    def list_mrs(self, project: Project, **params: Any) -> list[dict]:
        return self._paginate(f"{self._project(project)}/merge_requests", params)

    def mrs_for_commit(self, project: Project, sha: str) -> list[dict]:
        return self._paginate(
            f"{self._project(project)}/repository/commits/{quote(sha, safe='')}/merge_requests"
        )

    def create_mr(
        self,
        project: Project,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
        labels: Iterable[str] = (),
    ) -> dict:
        payload: dict[str, Any] = {
            "source_branch": source_branch,
            "target_branch": target_branch,
            "title": title,
            "description": description,
        }
        if label_text := _labels(labels):
            payload["labels"] = label_text
        return self._write("POST", f"{self._project(project)}/merge_requests", payload)

    def list_mr_pipelines(self, project: Project, iid: int) -> list[dict]:
        return self._paginate(f"{self._mr(project, iid)}/pipelines")

    # ------------------------------------------------------------------ issues

    def get_issue(self, project: Project, iid: int) -> dict:
        return self._get_object(self._issue(project, iid))

    def list_issues(self, project: Project, **params: Any) -> list[dict]:
        return self._paginate(f"{self._project(project)}/issues", params)

    def create_issue(
        self,
        project: Project,
        title: str,
        description: str,
        labels: Iterable[str] = (),
        issue_type: str = "issue",
    ) -> dict:
        payload: dict[str, Any] = {"title": title, "description": description, "issue_type": issue_type}
        if label_text := _labels(labels):
            payload["labels"] = label_text
        return self._write("POST", f"{self._project(project)}/issues", payload)

    def create_issue_note(self, project: Project, iid: int, body: str) -> dict:
        return self._write("POST", f"{self._issue(project, iid)}/notes", {"body": body})

    def update_issue_note(self, project: Project, iid: int, note_id: int, body: str) -> dict:
        return self._write("PUT", f"{self._issue(project, iid)}/notes/{int(note_id)}", {"body": body})

    def upsert_issue_note(self, project: Project, iid: int, marker: str, body: str) -> dict:
        existing = first_note_with_marker(self.list_issue_notes(project, iid), marker)
        return self._upsert(
            existing,
            lambda note_id: self.update_issue_note(project, iid, note_id, body),
            lambda: self.create_issue_note(project, iid, body),
        )

    def list_issue_notes(self, project: Project, iid: int) -> list[dict]:
        return self._paginate(
            f"{self._issue(project, iid)}/notes",
            {"sort": "desc", "order_by": "created_at"},
            max_pages=NOTES_MAX_PAGES,
        )

    def update_issue_labels(
        self, project: Project, iid: int, add: Iterable[str] = (), remove: Iterable[str] = ()
    ) -> dict:
        payload = {
            key: value
            for key, value in (("add_labels", _labels(add)), ("remove_labels", _labels(remove)))
            if value
        }
        if not payload:
            return {}
        return self._write("PUT", self._issue(project, iid), payload)

    # ------------------------------------------------------------------ repository

    def list_tags(self, project: Project, search: str | None = None) -> list[dict]:
        params = {"search": search} if search else {}
        return self._paginate(f"{self._project(project)}/repository/tags", params)

    def get_file(self, project: Project, path: str, ref: str) -> str | None:
        """Raw file content at ``ref`` (decoded as UTF-8), or None if the file or ref does not exist."""
        data = self.get_file_bytes(project, path, ref)
        return None if data is None else data.decode("utf-8", errors="replace")

    def get_file_bytes(self, project: Project, path: str, ref: str) -> bytes | None:
        """Raw file bytes at ``ref``, or None on 404."""
        return self._get_optional_bytes(
            f"{self._project(project)}/repository/files/{quote(path, safe='')}/raw", {"ref": ref}
        )

    def create_branch(self, project: Project, branch: str, ref: str) -> dict:
        return self._write(
            "POST", f"{self._project(project)}/repository/branches", {"branch": branch, "ref": ref}
        )

    def create_commit(
        self,
        project: Project,
        branch: str,
        message: str,
        actions: list[dict],
        start_branch: str | None = None,
    ) -> dict:
        payload: dict[str, Any] = {"branch": branch, "commit_message": message, "actions": actions}
        if start_branch:
            payload["start_branch"] = start_branch
        return self._write("POST", f"{self._project(project)}/repository/commits", payload)

    def get_commit(self, project: Project, sha: str) -> dict:
        return self._get_object(f"{self._project(project)}/repository/commits/{quote(sha, safe='')}")

    def get_member(self, project: Project, user_id: int) -> dict | None:
        """The (direct or inherited) project member, or None if the user is not a member."""
        response = self._checked(
            "GET", f"{self._project(project)}/members/all/{int(user_id)}", missing_ok=True
        )
        return None if response is None else self._json_object(response, "GET members")

    # ------------------------------------------------------------------ CI

    def download_artifact(self, project: Project, ref: str, job: str, path: str) -> bytes | None:
        """A file from the latest successful ``job`` artifacts on ``ref``, or None if there is none."""
        return self._get_optional_bytes(
            f"{self._project(project)}/jobs/artifacts/{quote(ref, safe='')}/raw/{quote(path.lstrip('/'), safe='/')}",
            {"job": job},
        )

    # ------------------------------------------------------------------ Duo Agent Platform and GraphQL

    def start_flow(
        self,
        project_id: Project,
        consumer_id: int | str,
        goal: str,
        additional_context: list | None = None,
    ) -> dict:
        """Start an enabled AI Catalog flow through the Flows REST API (needs a user PAT, not a job token)."""
        consumer = str(consumer_id).strip()
        payload: dict[str, Any] = {
            "project_id": str(project_id),
            "ai_catalog_item_consumer_id": int(consumer) if consumer.isdigit() else consumer,
            "goal": goal,
            "start_workflow": True,
        }
        if additional_context:
            payload["additional_context"] = additional_context
        return self._write("POST", "/ai/duo_workflows/workflows", payload)

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> dict:
        response = self._checked(
            "POST", f"{self.base_url}/api/graphql", json={"query": query, "variables": dict(variables or {})}
        )
        document = self._json_object(response, "GraphQL")
        errors = document.get("errors")
        if errors:
            messages = "; ".join(str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in errors)
            raise GitLabError(f"GraphQL query failed: {messages}", status=response.status_code)
        data = document.get("data")
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------ plumbing

    def _project(self, project: Project) -> str:
        return f"/projects/{encode_project(project)}"

    def _mr(self, project: Project, iid: int) -> str:
        return f"{self._project(project)}/merge_requests/{int(iid)}"

    def _issue(self, project: Project, iid: int) -> str:
        return f"{self._project(project)}/issues/{int(iid)}"

    def _url(self, path: str) -> str:
        return path if "://" in path else f"{self._api}{path}"

    def _auth_headers(self, url: str) -> dict[str, str]:
        if self.token is None or _origin(url) != self._origin:
            return {}
        header = AUTH_HEADERS[self.token_kind]
        return {header: f"Bearer {self.token}" if header == "Authorization" else self.token}

    def _send(self, method: str, url: str, params: Mapping[str, Any] | None, json: Any) -> httpx.Response:
        """One attempt, following GET redirects; credentials never leave the GitLab origin."""
        response = self._http.request(method, url, params=params, json=json, headers=self._auth_headers(url))
        hops = 0
        while method == "GET" and response.is_redirect and hops < MAX_REDIRECTS:
            target = str(response.url.join(response.headers["Location"]))
            response = self._http.request("GET", target, headers=self._auth_headers(target))
            hops += 1
        return response

    def _request(
        self, method: str, path: str, *, params: Mapping[str, Any] | None = None, json: Any = None
    ) -> httpx.Response:
        url = self._url(path)
        attempt = 0
        while True:
            try:
                response = self._send(method, url, params, json)
            except httpx.TransportError as exc:
                if attempt < self._max_retries and (
                    method in IDEMPOTENT_METHODS or isinstance(exc, _UNSENT_ERRORS)
                ):
                    self._pause(attempt, None, f"{method} {path}: {type(exc).__name__}")
                    attempt += 1
                    continue
                raise GitLabError(f"GitLab {method} {path} failed: {type(exc).__name__}: {exc}") from exc
            status = response.status_code
            retryable = status == 429 or (status in RETRY_STATUSES and method in IDEMPOTENT_METHODS)
            if retryable and attempt < self._max_retries:
                self._pause(attempt, response.headers.get("Retry-After"), f"{method} {path}: HTTP {status}")
                attempt += 1
                continue
            return response

    def _pause(self, attempt: int, retry_after: str | None, what: str) -> None:
        delay = self._backoff_seconds * (2**attempt)
        if retry_after and retry_after.strip().isdigit():
            delay = max(delay, min(float(retry_after.strip()), MAX_RETRY_AFTER_SECONDS))
        log.info("retrying %s in %.1f s", what, delay)
        self._sleep(delay)

    def _checked(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        missing_ok: bool = False,
    ) -> httpx.Response | None:
        log.debug("GitLab %s %s", method, path)
        response = self._request(method, path, params=params, json=json)
        if missing_ok and response.status_code == 404:
            return None
        if response.is_error or response.is_redirect:
            body = response.text[:_ERROR_BODY_CHARS]
            short = " ".join(body.split())[:_MESSAGE_BODY_CHARS]
            raise GitLabError(
                f"GitLab {method} {path} failed with HTTP {response.status_code}: {short}",
                status=response.status_code,
                body=body,
            )
        return response

    def _json(self, response: httpx.Response, what: str) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise GitLabError(f"GitLab {what} returned invalid JSON", status=response.status_code) from exc

    def _json_object(self, response: httpx.Response | None, what: str) -> dict:
        data = self._json(response, what) if response is not None else None
        if not isinstance(data, dict):
            raise GitLabError(f"GitLab {what} returned {type(data).__name__}, expected an object")
        return data

    def _get_object(self, path: str, params: Mapping[str, Any] | None = None) -> dict:
        return self._json_object(self._checked("GET", path, params=params), f"GET {path}")

    def _get_optional_bytes(self, path: str, params: Mapping[str, Any]) -> bytes | None:
        response = self._checked("GET", path, params=params, missing_ok=True)
        return None if response is None else response.content

    def _paginate(
        self, path: str, params: Mapping[str, Any] | None = None, *, max_pages: int = DEFAULT_MAX_PAGES
    ) -> list[dict]:
        items: list[dict] = []
        page = 1
        for _ in range(max_pages):
            response = self._checked(
                "GET", path, params={**(params or {}), "per_page": PER_PAGE, "page": page}
            )
            data = self._json(response, f"GET {path}")
            if not isinstance(data, list):
                raise GitLabError(f"GitLab GET {path} returned {type(data).__name__}, expected a list")
            items.extend(item for item in data if isinstance(item, dict))
            next_page = response.headers.get("X-Next-Page", "").strip()
            if not next_page.isdigit():
                return items
            page = int(next_page)
        log.debug("GitLab GET %s: stopped after %d pages", path, max_pages)
        return items

    def _write(self, method: str, path: str, payload: Mapping[str, Any]) -> dict:
        if self.dry_run:
            log.info("dry run: would %s %s %s", method, path, _describe(payload))
            return {"dry_run": True}
        response = self._checked(method, path, json=dict(payload))
        if response is None or not response.content:
            return {}
        return self._json_object(response, f"{method} {path}")

    @staticmethod
    def _upsert(existing: dict | None, update: Callable[[int], dict], create: Callable[[], dict]) -> dict:
        if existing is not None and isinstance(existing.get("id"), int):
            try:
                return update(existing["id"])
            except GitLabError as exc:
                if exc.status not in (403, 404):
                    raise
                log.warning("cannot edit note %s (HTTP %s); posting a new one", existing["id"], exc.status)
        return create()
