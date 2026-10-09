from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from riskgate import pipeline_gen
from riskgate.config import Config, ConfigError, GcpConfig
from riskgate.pipeline_gen import (
    PlanError,
    build_child_pipeline,
    config_env,
    parse_plan,
    render_child_pipeline,
    render_config_dotenv,
    wif_audience,
)

ROLLOUT = {
    "canary_percent": 40,
    "bake_minutes": 6,
    "max_error_ratio": 0.0408,
    "max_p95_ms": 1200,
    "min_requests": 30,
    "synthetic_rps": 2.0,
}
IMAGE = "us-central1-docker.pkg.dev/demo/riskgate/riskgate@sha256:" + "a" * 64
PROVIDER = "projects/123456/locations/global/workloadIdentityPools/gitlab/providers/gitlab-com"
CONFIG_NEED = {"pipeline": "$PARENT_PIPELINE_ID", "job": "config:export"}
ROLLOUT_JOBS = ["canary:deploy", "canary:analyze", "promote", "rollback", "monitor:agent"]


def make_plan(autonomy: str = "hands-off", promotion: str | None = None, **overrides: Any) -> dict[str, Any]:
    rollout = dict(ROLLOUT)
    if promotion is not None:
        rollout["promotion"] = promotion
    plan = {
        "autonomy": autonomy,
        "rollout": rollout,
        "mr_iid": 12,
        "issue_iid": 7,
        "score": 0.231,
        "image": IMAGE,
        "gcp_enabled": True,
        "chaos_fault_rate": None,
        "version": "1.2.0",
    }
    plan.update(overrides)
    return plan


def render(plan: dict[str, Any]) -> dict[str, Any]:
    return yaml.safe_load(render_child_pipeline(plan))


def jobs(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key not in {"include", "stages", "variables"}}


def script(job: dict[str, Any]) -> str:
    return "\n".join(job["script"])


# --------------------------------------------------------------------------- promotion modes


@pytest.mark.parametrize(
    ("autonomy", "promotion", "deploy_when", "promote_when"),
    [
        ("hands-off", "auto", None, None),
        ("supervised", "manual", None, "manual"),
        ("assisted", "manual_all", "manual", "manual"),
    ],
)
def test_each_mode_renders_the_rollout_jobs(
    autonomy: str, promotion: str, deploy_when: str | None, promote_when: str | None
) -> None:
    document = render(make_plan(autonomy, promotion))

    assert list(jobs(document)) == ROLLOUT_JOBS
    assert document["include"] == [{"local": "ci/common.yml"}]
    assert document["stages"] == ["canary", "verify", "promote", "rollback", "monitor"]
    assert document["variables"]["RISKGATE_PROMOTION"] == promotion
    assert document["variables"]["RISKGATE_AUTONOMY"] == autonomy
    assert document["canary:deploy"].get("when") == deploy_when
    assert "when" not in document["canary:analyze"]
    assert document["promote"].get("when") == promote_when
    assert document["rollback"]["when"] == "on_failure"


@pytest.mark.parametrize("autonomy", ["supervised", "assisted"])
def test_manual_jobs_block_the_pipeline_and_ask_for_confirmation(autonomy: str) -> None:
    document = render(make_plan(autonomy))
    manual = [job for job in jobs(document).values() if job.get("when") == "manual"]

    assert manual
    for job in manual:
        assert job["allow_failure"] is False
        assert f"RiskGate {autonomy}, score 0.231" in job["manual_confirmation"]


def test_promotion_defaults_to_the_autonomy_level() -> None:
    assert parse_plan(make_plan("hands-off")).promotion == "auto"
    assert parse_plan(make_plan("supervised")).promotion == "manual"
    assert parse_plan(make_plan("assisted")).promotion == "manual_all"
    assert parse_plan(make_plan("blocked")).promotion == "manual_all"


@pytest.mark.parametrize(
    ("autonomy", "requested", "expected"),
    [("assisted", "auto", "manual_all"), ("supervised", "auto", "manual"), ("hands-off", "manual", "manual")],
)
def test_promotion_is_never_weaker_than_the_autonomy_level(
    autonomy: str, requested: str, expected: str
) -> None:
    assert parse_plan(make_plan(autonomy, requested)).promotion == expected


# --------------------------------------------------------------------------- job contents


def test_canary_analysis_uses_the_risk_proportional_rollout() -> None:
    document = render(make_plan("supervised", "manual"))
    analyze = document["canary:analyze"]

    assert "--percent 40" in script(analyze)
    assert "--minutes 6" in script(analyze)
    assert "--rollout rollout.json" in script(analyze)
    assert analyze["timeout"] == "26 minutes"
    assert analyze["artifacts"] == {"when": "always", "paths": ["rollout.json", "analysis.json"]}
    assert json.loads(document["variables"]["RISKGATE_ROLLOUT_JSON"]) == {**ROLLOUT, "promotion": "manual"}


def test_chaos_fault_rate_is_injected_on_the_canary_deploy_only() -> None:
    document = render(make_plan(chaos_fault_rate=0.5))

    assert "--env-var RISKGATE_FAULT_RATE=0.5" in script(document["canary:deploy"])
    others = [name for name, job in jobs(document).items() if name != "canary:deploy"]
    assert all("RISKGATE_FAULT_RATE" not in script(document[name]) for name in others)


@pytest.mark.parametrize("rate", [None, 0, 0.0])
def test_no_fault_injection_without_a_chaos_rate(rate: float | None) -> None:
    assert "RISKGATE_FAULT_RATE" not in render_child_pipeline(make_plan(chaos_fault_rate=rate))


def test_canary_deploy_tags_a_revision_and_exports_it() -> None:
    deploy = render(make_plan())["canary:deploy"]

    assert script(deploy) == (
        'riskgate-ops deploy --env production --image "$RISKGATE_IMAGE" --canary'
        ' --env-var "RISKGATE_VERSION=$RISKGATE_VERSION" --dotenv canary.env'
    )
    assert deploy["artifacts"] == {"when": "always", "reports": {"dotenv": "canary.env"}}
    assert deploy["environment"]["action"] == "prepare"


def test_promote_records_the_production_deployment() -> None:
    promote = render(make_plan())["promote"]

    assert promote["environment"] == {
        "name": "production",
        "url": "$RISKGATE_PRODUCTION_URL",
        "deployment_tier": "production",
    }
    assert promote["artifacts"] == {"reports": {"dotenv": "promote.env"}}
    assert (
        script(promote).splitlines()[0]
        == 'riskgate-ops promote --env production --revision "$RISKGATE_REVISION"'
    )
    assert (
        'riskgate summarize --outcome promoted --sha "$CI_COMMIT_SHA" --mr 12'
        ' --env-url "$RISKGATE_SERVICE_URL" --release v1.2.0'
    ) in script(promote)


def test_rollback_restores_service_then_opens_an_incident() -> None:
    rollback = render(make_plan())["rollback"]
    lines = rollback["script"]

    assert lines[0] == "riskgate-ops rollback --env production"
    assert "riskgate incident --mr 12" in lines[1]
    assert "--start-flow" in lines[1]
    assert "--analysis analysis.json" in lines[1]
    assert (
        lines[2] == 'riskgate summarize --outcome rolled_back --sha "$CI_COMMIT_SHA" --mr 12 --release v1.2.0'
    )
    assert {"job": "promote", "artifacts": False} in rollback["needs"]


def test_without_a_merge_request_there_is_no_incident_or_summary() -> None:
    document = render(make_plan("supervised", mr_iid=None))

    assert "riskgate incident" not in script(document["rollback"])
    assert "riskgate summarize" not in render_child_pipeline(make_plan("supervised", mr_iid=None))
    assert document["variables"]["RISKGATE_MR_IID"] == ""


def test_manual_promotion_reports_awaiting_promotion_after_the_analysis() -> None:
    assert "--outcome awaiting_promotion" in script(render(make_plan("supervised"))["canary:analyze"])
    assert "--outcome awaiting_promotion" not in script(render(make_plan("hands-off"))["canary:analyze"])


def test_without_a_version_the_revision_and_summaries_carry_none() -> None:
    document = render(make_plan(version=""))

    assert "RISKGATE_VERSION=" not in script(document["canary:deploy"])
    assert "--release" not in render_child_pipeline(make_plan(version=""))
    assert document["variables"]["RISKGATE_TAG"] == ""


def test_monitor_agent_is_optional_and_advisory() -> None:
    monitor = render(make_plan())["monitor:agent"]

    assert monitor["rules"] == [
        {"if": '$RISKGATE_AGENT_MONITOR == "always"', "when": "always"},
        {"if": '$RISKGATE_AGENT_MONITOR == "on_failure"', "when": "on_failure"},
    ]
    assert monitor["allow_failure"] is True
    assert monitor["script"] == ["sh scripts/ci/duo_monitor.sh monitor"]
    assert monitor["extends"] == [".python", ".riskgate:id-token"]


def test_every_rollout_job_reads_the_parent_config_export() -> None:
    document = render(make_plan())

    for name in ROLLOUT_JOBS:
        assert CONFIG_NEED in document[name]["needs"], name
    for name in ROLLOUT_JOBS[:-1]:
        assert document[name]["extends"] == [".gcp"], name


# --------------------------------------------------------------------------- skipped rollouts


def test_without_google_cloud_a_single_job_explains_the_skip() -> None:
    document = render(make_plan(gcp_enabled=False))

    assert list(document) == ["stages", "rollout:skipped"]
    job = document["rollout:skipped"]
    assert job["stage"] == "rollout"
    assert job["image"] == "alpine:3.24"
    assert "RISKGATE_GCP_ENABLED=true" in script(job)
    assert "autonomy=hands-off" in script(job)


def test_without_an_image_the_rollout_is_skipped() -> None:
    document = build_child_pipeline(make_plan(image=""))

    assert list(document) == ["stages", "rollout:skipped"]
    assert "deploy:staging did not publish" in script(document["rollout:skipped"])


def test_skip_message_is_shell_quoted() -> None:
    line = build_child_pipeline(make_plan(gcp_enabled=False, score=None))["rollout:skipped"]["script"][1]

    assert line == "echo 'Decision: autonomy=hands-off, promotion=auto, score=n/a, MR !12.'"


# --------------------------------------------------------------------------- rendering


def test_rendering_is_deterministic_and_marked_as_generated() -> None:
    first = render_child_pipeline(make_plan("supervised", chaos_fault_rate=0.25))
    second = render_child_pipeline(make_plan("supervised", chaos_fault_rate=0.25))

    assert first == second
    assert first.startswith("# Generated by riskgate.pipeline_gen")
    assert "\r" not in first


def test_digit_strings_are_accepted_for_iids() -> None:
    plan = parse_plan(make_plan(mr_iid="12", issue_iid="7"))

    assert (plan.mr_iid, plan.issue_iid) == (12, 7)


def test_rollout_values_are_normalized() -> None:
    plan = parse_plan(make_plan(rollout={**ROLLOUT, "canary_percent": 40.0, "synthetic_rps": 2}))

    assert plan.rollout["canary_percent"] == 40
    assert isinstance(plan.rollout["canary_percent"], int)
    assert plan.rollout["synthetic_rps"] == 2.0
    assert isinstance(plan.rollout["synthetic_rps"], float)


@pytest.mark.parametrize(
    "overrides",
    [
        {"autonomy": "yolo"},
        {"rollout": None},
        {"rollout": {k: v for k, v in ROLLOUT.items() if k != "bake_minutes"}},
        {"rollout": {**ROLLOUT, "canary_percent": 0}},
        {"rollout": {**ROLLOUT, "canary_percent": 101}},
        {"rollout": {**ROLLOUT, "canary_percent": 40.5}},
        {"rollout": {**ROLLOUT, "bake_minutes": 0}},
        {"rollout": {**ROLLOUT, "bake_minutes": 90}},
        {"rollout": {**ROLLOUT, "max_error_ratio": 1.5}},
        {"rollout": {**ROLLOUT, "max_p95_ms": 0}},
        {"rollout": {**ROLLOUT, "min_requests": -1}},
        {"rollout": {**ROLLOUT, "synthetic_rps": 0}},
        {"rollout": {**ROLLOUT, "max_p95_ms": True}},
        {"rollout": {**ROLLOUT, "synthetic_rps": float("nan")}},
        {"rollout": {**ROLLOUT, "promotion": "sometimes"}},
        {"mr_iid": -1},
        {"mr_iid": "twelve"},
        {"issue_iid": True},
        {"score": 1.5},
        {"score": "high"},
        {"image": "registry/image with space"},
        {"image": "registry/image;rm -rf /"},
        {"image": 42},
        {"gcp_enabled": "true"},
        {"chaos_fault_rate": 1.5},
        {"version": "1.2.0 beta"},
        {"version": 1},
    ],
)
def test_invalid_plans_are_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(PlanError):
        render_child_pipeline(make_plan(**overrides))


# --------------------------------------------------------------------------- config dotenv


def test_config_dotenv_has_the_non_empty_settings() -> None:
    values = config_env(Config())

    assert values["RISKGATE_GCP_REGION"] == "us-central1"
    assert values["RISKGATE_AR_REPO"] == "riskgate"
    assert values["RISKGATE_SERVICE_PRODUCTION"] == "riskgate-ledger"
    assert values["RISKGATE_OIDC_AUDIENCE"] == "riskgate"
    assert "RISKGATE_GCP_PROJECT" not in values
    assert "RISKGATE_WIF_AUDIENCE" not in values


def test_config_dotenv_never_carries_the_gcp_switch() -> None:
    config = Config(gcp=GcpConfig(enabled=True, wif_provider=PROVIDER))

    assert "RISKGATE_GCP_ENABLED" not in config_env(config)


@pytest.mark.parametrize("provider", [PROVIDER, f"//iam.googleapis.com/{PROVIDER}", f" {PROVIDER} "])
def test_wif_audience_is_the_providers_default_audience(provider: str) -> None:
    expected = f"https://iam.googleapis.com/{PROVIDER}"

    assert wif_audience(provider) == expected
    assert config_env(Config(gcp=GcpConfig(wif_provider=provider)))["RISKGATE_WIF_AUDIENCE"] == expected


def test_wif_audience_of_no_provider_is_empty() -> None:
    assert wif_audience("") == ""


def test_config_dotenv_format() -> None:
    text = render_config_dotenv(Config(gcp=GcpConfig(project_id="demo", wif_provider=PROVIDER)))

    assert text.endswith("\n")
    for line in text.splitlines():
        key, _, value = line.partition("=")
        assert key.startswith("RISKGATE_") and value
        assert '"' not in value and "'" not in value
    assert "RISKGATE_GCP_PROJECT=demo\n" in text


def test_config_dotenv_rejects_multiline_values() -> None:
    with pytest.raises(ConfigError, match="RISKGATE_GCP_PROJECT"):
        render_config_dotenv(Config(gcp=GcpConfig(project_id="demo\nINJECTED=1")))


# --------------------------------------------------------------------------- command line


def test_config_env_command_writes_the_dotenv(tmp_path: Path) -> None:
    config = tmp_path / "config.yml"
    config.write_text("version: 1\ngcp:\n  project_id: demo\n", encoding="utf-8")
    out = tmp_path / "riskgate-config.env"

    assert pipeline_gen.main(["config-env", "--config", str(config), "--out", str(out)]) == 0
    assert "RISKGATE_GCP_PROJECT=demo\n" in out.read_text(encoding="utf-8")
    assert b"\r" not in out.read_bytes()


def test_config_env_command_reports_an_invalid_config(tmp_path: Path) -> None:
    config = tmp_path / "config.yml"
    config.write_text("gcp: [unterminated\n", encoding="utf-8")

    assert pipeline_gen.main(["config-env", "--config", str(config), "--out", str(tmp_path / "x.env")]) == 1
    assert not (tmp_path / "x.env").exists()


def test_rollout_command_uses_the_policy(tmp_path: Path, repo_root: Path) -> None:
    out = tmp_path / "rollout.json"
    policy = repo_root / ".riskgate" / "policy.yml"

    code = pipeline_gen.main(
        ["rollout", "--policy", str(policy), "--score", "0.5", "--autonomy", "supervised", "--out", str(out)]
    )

    rollout = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    assert set(rollout) == {*ROLLOUT, "promotion"}
    assert rollout["promotion"] == "manual"


def test_rollout_command_reports_a_missing_policy(tmp_path: Path) -> None:
    args = ["rollout", "--policy", str(tmp_path / "none.yml"), "--score", "0.5", "--autonomy", "supervised"]

    assert pipeline_gen.main([*args, "--out", str(tmp_path / "rollout.json")]) == 1
