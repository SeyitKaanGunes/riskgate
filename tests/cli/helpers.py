from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from riskgate.policy import Policy
from riskgate.rollout import rollout_for
from riskgate.scoring import Contribution, Decision, FiredRule
from riskgate.semantic import SemanticVerdict, render_semantic_note

GITLAB = "https://gitlab.example.com"
API = f"{GITLAB}/api/v4"
PROJECT_ID = "42"
PROJECT = f"{API}/projects/{PROJECT_ID}"
PROJECT_URL = f"{GITLAB}/group/app"
LEDGER = "https://ledger.example.com"
SHA = "c" * 40
BASE_SHA = "b" * 40

# Authors: 1 is a Developer member, 99 is an outsider.
MEMBER = {"id": 1, "username": "ai-riskgate-delivery-hackathon"}
OUTSIDER = {"id": 99, "username": "mallory"}


def make_decision(
    policy: Policy,
    *,
    autonomy: str = "hands-off",
    score: float = 0.2,
    mr_iid: int = 7,
    issue_iid: int | None = 3,
    fired_rules: list[FiredRule] | None = None,
) -> Decision:
    context: dict[str, Any] = {
        "project_id": PROJECT_ID,
        "mr_iid": mr_iid,
        "sha": SHA,
        "pipeline_url": f"{PROJECT_URL}/-/pipelines/900",
    }
    if issue_iid is not None:
        context["issue_iid"] = issue_iid
    return Decision(
        score=score,
        hard_score=score,
        semantic_score=0.2,
        autonomy=autonomy,
        band_autonomy=autonomy,
        contributions=[Contribution("diff_size", 12, 0.38, 1.2, 0.456)],
        fired_rules=fired_rules or [],
        top_drivers=["diff_size"],
        missing_inputs=[],
        areas=["src/app"],
        rollout=rollout_for(score, autonomy, policy),
        policy_version=1,
        policy_sha256="0" * 64,
        context=context,
    )


def note(note_id: int, body: str, author: dict | None = None, *, system: bool = False) -> dict:
    return {"id": note_id, "body": body, "author": author or MEMBER, "system": system}


def semantic_body(score: float, sha: str | None, **fields: Any) -> str:
    verdict = SemanticVerdict(score=score, level="low", summary="Reviewed.", sha=sha, **fields)
    return render_semantic_note(verdict)


def member(access_level: int = 30) -> dict:
    return {"id": 1, "username": MEMBER["username"], "access_level": access_level}


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args], cwd=repo, env=env, check=True, capture_output=True
    )
    return result.stdout.decode("utf-8").strip()


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")
