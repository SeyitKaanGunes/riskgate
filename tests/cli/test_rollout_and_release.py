from __future__ import annotations

import json
import sys
import types
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import respx

from riskgate.cli import latest_version, next_version
from riskgate.policy import Policy
from riskgate.report import to_markdown
from riskgate.rollout import rollout_for

from .helpers import LEDGER, OUTSIDER, PROJECT, PROJECT_URL, SHA, make_decision, member, note, semantic_body

MERGED_MR = {
    "iid": 7,
    "state": "merged",
    "merge_commit_sha": SHA,
    "title": "Add the stats endpoint",
    "description": "Adds /api/stats.\n\nCloses #3",
    "labels": ["riskgate", "riskgate::supervised"],
    "web_url": f"{PROJECT_URL}/-/merge_requests/7",
}


@pytest.fixture
def router(ci_env: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[respx.MockRouter]:
    monkeypatch.setenv("CI_COMMIT_SHA", SHA)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{PROJECT}/members/all/1").respond(json=member())
        mock.get(f"{PROJECT}/members/all/{OUTSIDER['id']}").respond(404)
        yield mock


@pytest.fixture
def rendered(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """A stand-in for W6's riskgate.pipeline_gen that records the plans it renders."""
    plans: list[dict] = []
    module = types.ModuleType("riskgate.pipeline_gen")

    def render_child_pipeline(plan: dict) -> str:
        plans.append(plan)
        return f"# {plan['autonomy']}\nstages: [rollout]\n"

    module.render_child_pipeline = render_child_pipeline  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "riskgate.pipeline_gen", module)
    return plans


def mr_routes(router: respx.MockRouter, mrs: list[dict], notes: list[dict] | None = None) -> None:
    router.get(f"{PROJECT}/repository/commits/{SHA}/merge_requests").respond(json=mrs)
    router.get(f"{PROJECT}/merge_requests/7/notes").respond(json=notes or [])


# --------------------------------------------------------------------------- rollout-plan


def test_plan_from_the_ledger(
    router: respx.MockRouter,
    rendered: list[dict],
    policy: Policy,
    tmp_path: Path,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RISKGATE_IMAGE", "registry.example/app@sha256:abc")
    monkeypatch.setenv("RISKGATE_VERSION", "v1.4.0")
    monkeypatch.setenv("RISKGATE_GCP_ENABLED", "true")
    monkeypatch.setenv("RISKGATE_CHAOS_CANARY_FAULT_RATE", "0.3")
    other = {**MERGED_MR, "iid": 6, "merge_commit_sha": "0" * 40}
    mr_routes(router, [other, MERGED_MR])
    decision = make_decision(policy, autonomy="hands-off", score=0.231, issue_iid=3)
    router.get(f"{LEDGER}/api/decisions/7").respond(
        json={**decision.to_dict(), "id": "mr-7", "outcome": "merged"}
    )
    out, env_out = tmp_path / "child-pipeline.yml", tmp_path / "rollout.env"

    assert run_cli("rollout-plan", "--out", str(out), "--env-out", str(env_out)) == 0

    assert rendered == [
        {
            "autonomy": "hands-off",
            "rollout": decision.rollout,
            "mr_iid": 7,
            "issue_iid": 3,
            "score": 0.231,
            "image": "registry.example/app@sha256:abc",
            "gcp_enabled": True,
            "chaos_fault_rate": 0.3,
            "version": "v1.4.0",
        }
    ]
    assert out.read_text(encoding="utf-8") == "# hands-off\nstages: [rollout]\n"
    assert env_out.read_text(encoding="utf-8").splitlines() == [
        "RISKGATE_AUTONOMY=hands-off",
        "RISKGATE_SCORE=0.231",
        "RISKGATE_CANARY_PERCENT=40",
        "RISKGATE_BAKE_MINUTES=6",
        "RISKGATE_MAX_ERROR_RATIO=0.0408",
        "RISKGATE_PROMOTION=auto",
        "RISKGATE_MR_IID=7",
        "RISKGATE_ISSUE_IID=3",
    ]


def test_plan_from_a_trusted_report_note(
    router: respx.MockRouter,
    rendered: list[dict],
    policy: Policy,
    tmp_path: Path,
    run_cli: Callable[..., int],
) -> None:
    trusted = make_decision(policy, autonomy="supervised", score=0.5)
    forged = make_decision(policy, autonomy="hands-off", score=0.01)
    mr_routes(
        router,
        [MERGED_MR],
        [note(3, to_markdown(forged), OUTSIDER), note(2, to_markdown(trusted))],
    )
    router.get(f"{LEDGER}/api/decisions/7").respond(404, json={"detail": "none"})
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 0
    assert (rendered[0]["autonomy"], rendered[0]["score"]) == ("supervised", 0.5)
    assert rendered[0]["rollout"] == trusted.rollout
    assert (rendered[0]["gcp_enabled"], rendered[0]["chaos_fault_rate"], rendered[0]["image"]) == (
        False,
        None,
        "",
    )


def test_plan_from_the_label(
    router: respx.MockRouter,
    rendered: list[dict],
    policy: Policy,
    tmp_path: Path,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RISKGATE_LEDGER_URL")
    mr_routes(router, [{**MERGED_MR, "labels": ["riskgate::assisted"]}])
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 0
    plan = rendered[0]
    assert (plan["autonomy"], plan["score"], plan["mr_iid"], plan["issue_iid"]) == ("assisted", 0.5, 7, 3)
    assert plan["rollout"] == rollout_for(0.5, "assisted", policy)


def test_plan_without_decision_or_label_is_supervised(
    router: respx.MockRouter,
    rendered: list[dict],
    policy: Policy,
    tmp_path: Path,
    run_cli: Callable[..., int],
) -> None:
    mr_routes(router, [{**MERGED_MR, "labels": ["riskgate"]}])
    router.get(f"{LEDGER}/api/decisions/7").respond(500)
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 0
    assert rendered[0]["autonomy"] == "supervised"
    assert rendered[0]["rollout"] == rollout_for(0.5, "supervised", policy)


def test_plan_without_a_merged_mr_is_supervised(
    router: respx.MockRouter, rendered: list[dict], tmp_path: Path, run_cli: Callable[..., int]
) -> None:
    mr_routes(router, [{**MERGED_MR, "state": "opened"}])
    assert run_cli("rollout-plan", "--sha", SHA, "--out", str(tmp_path / "c.yml")) == 0
    assert (rendered[0]["autonomy"], rendered[0]["mr_iid"], rendered[0]["issue_iid"]) == (
        "supervised",
        None,
        None,
    )


def test_plan_when_gitlab_is_down(
    router: respx.MockRouter, rendered: list[dict], tmp_path: Path, run_cli: Callable[..., int]
) -> None:
    router.get(f"{PROJECT}/repository/commits/{SHA}/merge_requests").respond(503)
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 0
    assert rendered[0]["autonomy"] == "supervised"


def test_plan_ignores_an_invalid_chaos_rate(
    router: respx.MockRouter,
    rendered: list[dict],
    tmp_path: Path,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("RISKGATE_CHAOS_CANARY_FAULT_RATE", "1.5")
    mr_routes(router, [])
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 0
    assert rendered[0]["chaos_fault_rate"] is None
    assert "RISKGATE_CHAOS_CANARY_FAULT_RATE" in caplog.text


def test_plan_fails_when_the_renderer_is_missing(
    router: respx.MockRouter, tmp_path: Path, run_cli: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "riskgate.pipeline_gen", None)
    mr_routes(router, [])
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 1
    assert not (tmp_path / "c.yml").exists()


# --------------------------------------------------------------------------- release-prep


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (["v0.1.0", "v0.10.0", "v0.9.3", "latest", "v1.0", "1.2.3", " v0.2.0 "], (0, 10, 0)),
        ([], None),
        (["release-1"], None),
    ],
)
def test_latest_version(tags: list[str], expected: tuple[int, int, int] | None) -> None:
    assert latest_version(tags) == expected


@pytest.mark.parametrize(
    ("current", "change_type", "title", "expected"),
    [
        (None, "feature", "BREAKING: anything", (0, 1, 0)),
        ((1, 2, 3), "feature", "Add stats", (1, 3, 0)),
        ((1, 2, 3), "fix", "Fix stats", (1, 2, 4)),
        ((1, 2, 3), None, "Tidy up", (1, 2, 4)),
        ((1, 2, 3), "fix", "Breaking change to the API", (2, 0, 0)),
        ((0, 4, 1), "docs", "[breaking] rename", (1, 0, 0)),
    ],
)
def test_next_version(
    current: tuple[int, int, int] | None, change_type: str | None, title: str, expected: tuple[int, int, int]
) -> None:
    assert next_version(current, change_type, title) == expected


def test_release_prep_for_a_feature(
    router: respx.MockRouter,
    policy: Policy,
    tmp_path: Path,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RISKGATE_IMAGE_DIGEST", "sha256:feed")
    tags = router.get(f"{PROJECT}/repository/tags").respond(json=[{"name": "v0.2.3"}, {"name": "v0.1.0"}])
    notes = [
        note(5, semantic_body(0.1, SHA, change_type="fix", release_note="Forged."), OUTSIDER),
        note(4, semantic_body(0.2, SHA, change_type="feature", release_note="New /api/stats endpoint.")),
    ]
    mr_routes(router, [MERGED_MR], notes)
    router.get(f"{LEDGER}/api/decisions/7").respond(json=make_decision(policy, score=0.231).to_dict())
    out = tmp_path / "release"

    assert run_cli("release-prep", "--out-dir", str(out)) == 0

    assert tags.calls.last.request.url.params["search"] == "^v"
    assert (out / "release.env").read_text(
        encoding="utf-8"
    ) == "RISKGATE_VERSION=0.3.0\nRISKGATE_TAG=v0.3.0\n"
    notes_md = (out / "notes.md").read_text(encoding="utf-8")
    assert notes_md.startswith("## v0.3.0\n")
    assert f"[!7 Add the stats endpoint]({PROJECT_URL}/-/merge_requests/7)" in notes_md
    assert "New /api/stats endpoint." in notes_md and "Forged." not in notes_md
    assert "RiskGate decision: score 0.231 → **hands-off**" in notes_md
    assert f"[Autonomy Ledger]({LEDGER}/decisions/7)" in notes_md
    assert "`sha256:feed`" in notes_md


def test_first_release_without_an_mr(
    router: respx.MockRouter, tmp_path: Path, run_cli: Callable[..., int]
) -> None:
    router.get(f"{PROJECT}/repository/tags").respond(json=[])
    mr_routes(router, [])
    assert run_cli("release-prep", "--out-dir", str(tmp_path)) == 0
    assert (tmp_path / "release.env").read_text(
        encoding="utf-8"
    ) == "RISKGATE_VERSION=0.1.0\nRISKGATE_TAG=v0.1.0\n"
    assert "Release of the default branch." in (tmp_path / "notes.md").read_text(encoding="utf-8")


def test_breaking_title_bumps_major(
    router: respx.MockRouter, tmp_path: Path, run_cli: Callable[..., int]
) -> None:
    router.get(f"{PROJECT}/repository/tags").respond(json=[{"name": "v1.4.2"}])
    mr_routes(router, [{**MERGED_MR, "title": "Breaking: drop the v1 API"}])
    router.get(f"{LEDGER}/api/decisions/7").respond(404)
    assert run_cli("release-prep", "--out-dir", str(tmp_path)) == 0
    assert "RISKGATE_TAG=v2.0.0" in (tmp_path / "release.env").read_text(encoding="utf-8")


def test_release_prep_fails_when_tags_cannot_be_read(
    router: respx.MockRouter, tmp_path: Path, run_cli: Callable[..., int]
) -> None:
    router.get(f"{PROJECT}/repository/tags").respond(401, json={"message": "401 Unauthorized"})
    assert run_cli("release-prep", "--out-dir", str(tmp_path)) == 1
    assert not (tmp_path / "release.env").exists()


def test_release_prep_needs_a_project(
    tmp_path: Path, run_cli: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    assert run_cli("release-prep", "--out-dir", str(tmp_path)) == 1
    assert "CI_PROJECT_ID" in caplog.text


def test_plan_dotenv_is_valid_dotenv(
    router: respx.MockRouter, rendered: list[dict], tmp_path: Path, run_cli: Callable[..., int]
) -> None:
    mr_routes(router, [])
    env_out = tmp_path / "rollout.env"
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml"), "--env-out", str(env_out)) == 0
    pairs = dict(line.split("=", 1) for line in env_out.read_text(encoding="utf-8").splitlines())
    assert pairs["RISKGATE_MR_IID"] == "" and pairs["RISKGATE_PROMOTION"] == "manual"
    assert json.loads(json.dumps(rendered[0]))  # the plan is plain JSON data


@pytest.mark.parametrize("bad_autonomy", [True, False])
def test_plan_skips_unusable_ledger_records(
    router: respx.MockRouter,
    rendered: list[dict],
    policy: Policy,
    tmp_path: Path,
    run_cli: Callable[..., int],
    bad_autonomy: bool,
) -> None:
    mr_routes(router, [{**MERGED_MR, "labels": ["riskgate::assisted"]}])
    record = (
        {**make_decision(policy).to_dict(), "autonomy": "yolo"} if bad_autonomy else {"outcome": "merged"}
    )
    router.get(f"{LEDGER}/api/decisions/7").respond(json=record)
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 0
    assert rendered[0]["autonomy"] == "assisted"


def test_a_rejected_plan_is_a_clear_error(
    router: respx.MockRouter,
    tmp_path: Path,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    module = types.ModuleType("riskgate.pipeline_gen")

    def reject(plan: dict) -> str:
        raise ValueError("image is not a plain image reference")

    module.render_child_pipeline = reject  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "riskgate.pipeline_gen", module)
    mr_routes(router, [])
    assert run_cli("rollout-plan", "--out", str(tmp_path / "c.yml")) == 1
    assert "image is not a plain image reference" in caplog.text


def test_plan_is_accepted_by_the_real_pipeline_gen(
    router: respx.MockRouter,
    policy: Policy,
    tmp_path: Path,
    run_cli: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contract check with W6: every plan this command builds must render."""
    pytest.importorskip("riskgate.pipeline_gen")
    yaml = pytest.importorskip("yaml")
    monkeypatch.setenv("RISKGATE_IMAGE", "registry.example.com/group/app@sha256:" + "a" * 64)
    monkeypatch.setenv("RISKGATE_VERSION", "1.4.0")
    monkeypatch.setenv("RISKGATE_GCP_ENABLED", "true")
    monkeypatch.setenv("RISKGATE_CHAOS_CANARY_FAULT_RATE", "0.3")
    mr_routes(router, [MERGED_MR])
    for autonomy, score in (("hands-off", 0.1), ("supervised", 0.5), ("assisted", 0.9)):
        router.get(f"{LEDGER}/api/decisions/7").respond(
            json=make_decision(policy, autonomy=autonomy, score=score).to_dict()
        )
        out = tmp_path / f"{autonomy}.yml"
        assert run_cli("rollout-plan", "--out", str(out)) == 0
        assert isinstance(yaml.safe_load(out.read_text(encoding="utf-8")), dict)
