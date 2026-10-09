from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from riskgate.cli import build_parser, issue_iid_from_description, main
from riskgate.features import from_json
from riskgate.policy import Policy
from riskgate.report import REPORT_MARKER

from .helpers import SHA, commit_all, git, make_decision, write_json

FIXTURES = Path(__file__).resolve().parent.parent / "engine" / "fixtures"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def features_file(tmp_path: Path, run_cli: Callable[..., int]) -> Path:
    out = tmp_path / "features.json"
    code = run_cli(
        "features",
        "--diff-file",
        str(FIXTURES / "diffs" / "small_feature.diff"),
        "--reports-dir",
        str(FIXTURES / "reports" / "clean"),
        "--coverage",
        str(FIXTURES / "coverage" / "coverage.xml"),
        "--baseline-coverage",
        str(FIXTURES / "coverage" / "coverage.xml"),
        "--sbom",
        str(FIXTURES / "sbom" / "current.cdx.json"),
        "--baseline-sbom",
        str(FIXTURES / "sbom" / "baseline.cdx.json"),
        "--fix-attempts",
        "2",
        "--out",
        str(out),
    )
    assert code == 0
    return out


# --------------------------------------------------------------------------- features


def test_features_from_a_diff_file(features_file: Path) -> None:
    features = from_json(read_json(features_file))
    assert features.changed_files
    assert features.raw["fix_attempts"] == 2
    assert features.raw["coverage_drop"] == 0.0
    assert {"coverage", "baseline_coverage", "sbom", "baseline_sbom", "security_reports"}.isdisjoint(
        features.missing_inputs
    )
    assert "area_trust" in features.missing_inputs


def test_features_with_missing_optional_inputs(tmp_path: Path, run_cli: Callable[..., int]) -> None:
    out = tmp_path / "f.json"
    diff = str(FIXTURES / "diffs" / "docs_only.diff")
    assert (
        run_cli("features", "--diff-file", diff, "--coverage", str(tmp_path / "nope.xml"), "--out", str(out))
        == 0
    )
    assert {"coverage", "sbom", "security_reports"} <= set(read_json(out)["missing_inputs"])


def test_features_ignores_an_invalid_sbom(tmp_path: Path, run_cli: Callable[..., int]) -> None:
    bad = write_json(tmp_path / "bad.cdx.json", {"bomFormat": "SPDX"})
    out = tmp_path / "f.json"
    diff = str(FIXTURES / "diffs" / "small_feature.diff")
    assert run_cli("features", "--diff-file", diff, "--sbom", str(bad), "--out", str(out)) == 0
    assert "sbom" in read_json(out)["missing_inputs"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_features_from_git(
    tmp_path: Path, run_cli: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    base = commit_all(repo, "base")
    (repo / "README.md").write_text("hello world\n", encoding="utf-8")
    commit_all(repo, "docs")
    monkeypatch.chdir(repo)
    assert run_cli("features", "--base", base, "--out", "features.json") == 0
    assert read_json(repo / "features.json")["changed_files"] == ["README.md"]


def test_features_needs_a_diff_source(
    tmp_path: Path, run_cli: Callable[..., int], caplog: pytest.LogCaptureFixture
) -> None:
    assert run_cli("features", "--out", str(tmp_path / "f.json")) == 1
    assert "--base SHA" in caplog.text


def test_features_with_a_missing_diff_file(tmp_path: Path, run_cli: Callable[..., int]) -> None:
    assert (
        run_cli("features", "--diff-file", str(tmp_path / "none.diff"), "--out", str(tmp_path / "f.json"))
        == 1
    )


# --------------------------------------------------------------------------- score


def test_score_writes_all_outputs(features_file: Path, tmp_path: Path, run_cli: Callable[..., int]) -> None:
    semantic = write_json(
        tmp_path / "semantic.json", {"score": 0.15, "summary": "small", "change_type": "feature"}
    )
    trust = write_json(tmp_path / "trust.json", {"areas": [], "max_failure_rate": 0.0})
    context = write_json(tmp_path / "ctx.json", {"mr_iid": 12, "sha": SHA})
    out = tmp_path / "out"
    code = run_cli(
        "score",
        "--features",
        str(features_file),
        "--semantic",
        str(semantic),
        "--trust",
        str(trust),
        "--context",
        str(context),
        "--out-dir",
        str(out),
    )
    assert code == 0
    decision = read_json(out / "decision.json")
    assert decision["schema"] == "riskgate.decision/v1"
    assert decision["semantic_score"] == 0.15
    assert decision["context"] == {"mr_iid": 12, "sha": SHA}
    assert "area_trust" not in decision["missing_inputs"]
    assert read_json(out / "rollout.json") == decision["rollout"]
    assert (out / "report.md").read_text(encoding="utf-8").startswith(REPORT_MARKER)
    env = (out / "riskgate.env").read_text(encoding="utf-8")
    assert env.splitlines()[1] == f"RISKGATE_AUTONOMY={decision['autonomy']}"


def test_score_without_semantic_or_trust(
    features_file: Path, tmp_path: Path, run_cli: Callable[..., int]
) -> None:
    bad_semantic = write_json(tmp_path / "semantic.json", {"summary": "no score"})
    out = tmp_path / "out"
    assert (
        run_cli(
            "score", "--features", str(features_file), "--semantic", str(bad_semantic), "--out-dir", str(out)
        )
        == 0
    )
    decision = read_json(out / "decision.json")
    assert decision["semantic_score"] is None
    assert {"semantic", "area_trust"} <= set(decision["missing_inputs"])
    missing = str(tmp_path / "absent.json")
    assert (
        run_cli("score", "--features", str(features_file), "--semantic", missing, "--out-dir", str(out)) == 0
    )


@pytest.mark.parametrize("content", ["{not json", json.dumps({"values": {}}), json.dumps([1, 2])])
def test_score_rejects_bad_features(tmp_path: Path, run_cli: Callable[..., int], content: str) -> None:
    path = tmp_path / "features.json"
    path.write_text(content, encoding="utf-8")
    assert run_cli("score", "--features", str(path), "--out-dir", str(tmp_path / "out")) == 1


def test_invalid_policy_is_a_clear_error(
    features_file: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    policy = tmp_path / "policy.yml"
    policy.write_text("version: 2\n", encoding="utf-8")
    assert main(["--policy", str(policy), "score", "--features", str(features_file)]) == 1
    assert "policy" in caplog.text


# --------------------------------------------------------------------------- explain and config


def test_explain_prints_the_report(
    tmp_path: Path, policy: Policy, run_cli: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_json(tmp_path / "decision.json", make_decision(policy).to_dict())
    assert run_cli("explain", "--decision", str(path)) == 0
    assert capsys.readouterr().out.startswith(REPORT_MARKER)
    bad = write_json(tmp_path / "bad.json", {"schema": "other"})
    assert run_cli("explain", "--decision", str(bad)) == 1


def test_config_export_quotes_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.yml"
    config.write_text("version: 1\ngcp:\n  enabled: true\n  project_id: demo\n", encoding="utf-8")
    monkeypatch.setenv("RISKGATE_OPS_URL", "https://ops.example/run app")
    assert main(["config", "export", "--config", str(config)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "export RISKGATE_GCP_ENABLED=true" in lines
    assert "export RISKGATE_GCP_PROJECT=demo" in lines
    assert "export RISKGATE_OPS_URL='https://ops.example/run app'" in lines
    assert "export RISKGATE_LEDGER_STAGING_URL=''" in lines


def test_config_get(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = str(tmp_path / "none.yml")
    assert main(["--config", missing, "config", "get", "gcp.region"]) == 0
    assert main(["--config", missing, "config", "get", "gcp.enabled"]) == 0
    assert main(["--config", missing, "config", "get", "oidc"]) == 0
    assert capsys.readouterr().out.splitlines() == ["us-central1", "false", '{"audience": "riskgate"}']
    assert main(["--config", missing, "config", "get", "gcp.nope"]) == 1


# --------------------------------------------------------------------------- parsing and entry point


def test_global_flags_work_before_and_after_the_command() -> None:
    parser = build_parser()
    after = parser.parse_args(["explain", "--decision", "d.json", "--dry-run", "-v", "--policy", "p.yml"])
    assert (after.dry_run, after.verbose, after.policy, after.config) == (
        True,
        1,
        "p.yml",
        ".riskgate/config.yml",
    )
    before = parser.parse_args(["--dry-run", "--config", "c.yml", "explain", "--decision", "d.json"])
    assert (before.dry_run, before.verbose, before.config) == (True, 0, "c.yml")


def test_usage_errors_return_2_and_help_returns_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert main(["no-such-command"]) == 2
    assert main(["summarize", "--outcome", "exploded"]) == 2
    assert main(["--help"]) == 0
    assert "rollout-plan" in capsys.readouterr().out


def test_logs_go_to_stderr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["explain", "--decision", str(tmp_path / "missing.json")]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "riskgate ERROR decision file" in captured.err


@pytest.mark.parametrize(
    ("text", "iid"),
    [
        ("Implements the plan.\n\nCloses #12", 12),
        ("fixes #7 and closes #8", 7),
        ("Resolves: #3", 3),
        ("Relates to #4", None),
        ("Closes group/other#5", None),
        (None, None),
    ],
)
def test_issue_iid_from_description(text: str | None, iid: int | None) -> None:
    assert issue_iid_from_description(text) == iid
