"""Pure Cloud Run helpers and dry-run behaviour (no Google libraries involved)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from riskgate.config import Config, ServicesConfig
from riskgate.ops import gcp
from riskgate.ops.gcp import CloudRun, GcpError

from .helpers import point, series, traffic


def status(revision: str, percent: int, tag: str = "", *, latest: bool = False) -> SimpleNamespace:
    kind = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST" if latest else "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION"
    return SimpleNamespace(
        type_=kind, revision=revision, percent=percent, tag=tag, uri=f"https://{tag}.x" if tag else ""
    )


class Exploding:
    """A Google client stand-in that fails the test when touched."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"dry-run must not call the Google client ({name})")


# --------------------------------------------------------------------------- names


def test_service_name_maps_environments(config: Config) -> None:
    assert gcp.service_name(config, "staging") == "riskgate-ledger-staging"
    assert gcp.service_name(config, "production") == "riskgate-ledger"
    assert gcp.service_name(config, "ops") == "riskgate-ops"


def test_service_name_rejects_unknown_or_empty() -> None:
    with pytest.raises(GcpError, match="unknown environment 'dev'"):
        gcp.service_name(Config(), "dev")
    with pytest.raises(GcpError, match=r"services\.production is empty"):
        gcp.service_name(Config(services=ServicesConfig(production="")), "production")


@pytest.mark.parametrize("name", ["riskgate-ledger-00042-abc", "a", "svc-r20261010-120000"])
def test_check_name_accepts_dns_labels(name: str) -> None:
    assert gcp.check_name(name) == name


@pytest.mark.parametrize("name", ["", "Upper", "1starts-with-digit", "ends-with-", 'x" OR "1"="1', "a" * 64])
def test_check_name_rejects_everything_else(name: str) -> None:
    with pytest.raises(GcpError, match="invalid revision name"):
        gcp.check_name(name)


def test_revision_name_and_default_suffix() -> None:
    assert gcp.default_revision_suffix(0) == "r19700101-000000"
    assert gcp.revision_name("riskgate-ledger", "p42") == "riskgate-ledger-p42"
    with pytest.raises(GcpError, match="invalid revision suffix"):
        gcp.revision_name("riskgate-ledger", "P42")
    with pytest.raises(GcpError, match="at most 63"):
        gcp.revision_name("riskgate-ledger", "x" * 60)


# --------------------------------------------------------------------------- traffic


def test_tag_url_follows_cloud_run_naming() -> None:
    assert (
        gcp.tag_url("https://svc-123.us-central1.run.app", "canary")
        == "https://canary---svc-123.us-central1.run.app"
    )
    assert gcp.tag_url("https://svc-abc-uc.a.run.app/", "blue") == "https://blue---svc-abc-uc.a.run.app"


def test_traffic_entries_resolve_latest_and_shorten_names() -> None:
    entries = gcp.traffic_entries(
        [
            status("", 90, latest=True),
            status("projects/p/locations/l/services/s/revisions/s-002", 10, "canary"),
        ],
        "s-001",
    )
    assert entries == [
        {"revision": "s-001", "percent": 90, "tag": None, "uri": None, "latest": True},
        {"revision": "s-002", "percent": 10, "tag": "canary", "uri": "https://canary.x", "latest": False},
    ]


def test_revision_percentages_and_tags_merge_duplicate_entries() -> None:
    entries = [traffic("a", 60), traffic("a", 0, "blue"), traffic("b", 40), traffic("c", 0, "canary")]
    assert gcp.revision_percentages(entries) == {"a": 60, "b": 40, "c": 0}
    assert gcp.current_tags(entries) == {"blue": "a", "canary": "c"}
    assert gcp.serving_revisions(entries) == ["a", "b", "c"]


def test_stable_revision_skips_canary_and_breaks_ties_by_newer_name() -> None:
    assert gcp.stable_revision([traffic("s-001", 90), traffic("s-002", 10, "canary")]) == "s-001"
    assert gcp.stable_revision([traffic("s-001", 50), traffic("s-002", 50)]) == "s-002"
    assert gcp.stable_revision([traffic("s-002", 100, "canary")]) is None
    assert gcp.stable_revision([traffic("s-001", 0, "old"), traffic("s-002", 100, "canary")]) is None


def test_rollback_target_precedence() -> None:
    entries = [traffic("s-001", 90), traffic("s-002", 10, "canary")]
    assert gcp.rollback_target(entries) == "s-001"
    assert gcp.rollback_target(entries, stable_hint="s-000") == "s-000"
    assert gcp.rollback_target(entries, requested="s-003", stable_hint="s-000") == "s-003"
    with pytest.raises(GcpError, match="no rollback target"):
        gcp.rollback_target([traffic("s-002", 100, "canary")])
    with pytest.raises(GcpError, match="invalid revision name"):
        gcp.rollback_target(entries, requested="Bad Name")


@pytest.mark.parametrize(
    ("split", "message"),
    [
        ({"a": 60, "b": 30}, "add up to 100, got 90"),
        ({"a": 110, "b": -10}, "integer in \\[0, 100\\]"),
        ({"a": True}, "integer in \\[0, 100\\]"),
        ({"A": 100}, "invalid revision name"),
    ],
)
def test_validate_split_rejects_bad_splits(split: dict[str, Any], message: str) -> None:
    with pytest.raises(GcpError, match=message):
        gcp.validate_split(split)


def test_distribute_is_proportional_and_exact() -> None:
    assert gcp.distribute(75, {"a": 50, "b": 25}) == {"a": 50, "b": 25}
    assert gcp.distribute(10, {"b": 1, "a": 1, "c": 1}) == {"a": 4, "b": 3, "c": 3}
    assert gcp.distribute(1, {"a": 1, "b": 99}) == {"b": 1}
    assert gcp.distribute(0, {"a": 1}) == {}


def test_shift_split_spreads_the_remainder_over_serving_revisions() -> None:
    entries = [traffic("s-001", 100), traffic("s-002", 0, "canary")]
    assert gcp.shift_split(entries, "s-002", 25) == {"s-002": 25, "s-001": 75}
    assert gcp.shift_split(entries, "s-002", 100) == {"s-002": 100}
    three = [traffic("s-001", 60), traffic("s-002", 20), traffic("s-003", 20)]
    assert gcp.shift_split(three, "s-003", 0) == {"s-001": 75, "s-002": 25}


def test_shift_split_needs_somewhere_for_the_remainder() -> None:
    only = [traffic("s-002", 100, "canary")]
    with pytest.raises(GcpError, match="remaining 50% has nowhere to go"):
        gcp.shift_split(only, "s-002", 50)
    assert gcp.shift_split(only, "s-002", 50, fallback="s-001") == {"s-002": 50, "s-001": 50}
    with pytest.raises(GcpError, match="integer in"):
        gcp.shift_split(only, "s-002", 101)


def test_build_traffic_puts_tags_on_entries_or_zero_percent_targets() -> None:
    plan = gcp.build_traffic({"s-002": 10, "s-001": 90}, {"canary": "s-002", "blue": "s-002", "old": "s-000"})
    assert plan == [
        {"revision": "s-001", "percent": 90, "tag": None},
        {"revision": "s-002", "percent": 10, "tag": "blue"},
        {"revision": "s-002", "percent": 0, "tag": "canary"},
        {"revision": "s-000", "percent": 0, "tag": "old"},
    ]


def test_merge_tags_adds_moves_and_removes() -> None:
    assert gcp.merge_tags(
        {"canary": "s-001", "blue": "s-000"}, {"canary": "s-002", "blue": None, "x": None}
    ) == {"canary": "s-002"}


def test_inherited_env_drops_overridden_and_revision_scoped_variables() -> None:
    existing = [SimpleNamespace(name=n) for n in ("RISKGATE_ENV", "RISKGATE_FAULT_RATE", "RISKGATE_VERSION")]
    kept = gcp.inherited_env(existing, {"RISKGATE_VERSION": "1.2.0"})
    assert [var.name for var in kept] == ["RISKGATE_ENV"]


# --------------------------------------------------------------------------- metrics


def test_metric_filter_is_scoped_to_one_revision() -> None:
    text = gcp.metric_filter(
        gcp.REQUEST_COUNT_METRIC, service="svc", revision="svc-002", region="us-central1"
    )
    assert text == (
        'metric.type = "run.googleapis.com/request_count" AND resource.type = "cloud_run_revision" '
        'AND resource.labels.service_name = "svc" AND resource.labels.revision_name = "svc-002" '
        'AND resource.labels.location = "us-central1"'
    )
    with pytest.raises(GcpError):
        gcp.metric_filter(gcp.REQUEST_COUNT_METRIC, service="svc", revision='x" OR "', region="r")


def test_request_counts_and_latency_aggregate_over_points_and_classes() -> None:
    counts = [
        series([point(int64=90), point(int64=10)], response_code_class="2xx"),
        series([point(int64=5)], response_code_class="4xx"),
        series([point(int64=3), point(int64=2)], response_code_class="5xx"),
    ]
    assert gcp.sum_request_counts(counts) == (110, 5)
    assert gcp.max_point([series([point(double=180.0), point(double=240.5)])]) == 240.5
    assert gcp.max_point([]) is None
    assert gcp.summarize_metrics(110, 5, 240.54) == {
        "requests": 110,
        "errors_5xx": 5,
        "error_ratio": 0.0455,
        "p95_ms": 240.5,
    }
    assert gcp.summarize_metrics(0, 0, None) == {
        "requests": 0,
        "errors_5xx": 0,
        "error_ratio": 0.0,
        "p95_ms": None,
    }


# --------------------------------------------------------------------------- dry-run


@pytest.fixture
def dry(config: Config) -> CloudRun:
    return CloudRun(
        config,
        dry_run=True,
        environ={},
        services_client=Exploding(),
        revisions_client=Exploding(),
        metrics_client=Exploding(),
        clock=lambda: 0.0,
    )


def test_dry_run_reads_return_marked_placeholders(dry: CloudRun) -> None:
    service = dry.get_service("production")
    assert service["dry_run"] is True
    assert service["stable_revision"] == "riskgate-ledger-dry-run"
    assert dry.current_traffic("staging")["service"] == "riskgate-ledger-staging"
    assert dry.list_revisions("production")[0]["dry_run"] is True
    assert dry.revision_metrics("production", "riskgate-ledger-dry-run", 5) == {
        "requests": 0,
        "errors_5xx": 0,
        "error_ratio": 0.0,
        "p95_ms": None,
        "dry_run": True,
    }


def test_dry_run_deploy_describes_the_revision(dry: CloudRun) -> None:
    result = dry.deploy_revision(
        "production", "img@sha256:abc", tag="canary", no_traffic=True, env_vars={"RISKGATE_FAULT_RATE": "0.3"}
    )
    assert result == {
        "dry_run": True,
        "action": "deploy_revision",
        "env": "production",
        "service": "riskgate-ledger",
        "image": "img@sha256:abc",
        "revision": "riskgate-ledger-r19700101-000000",
        "tag": "canary",
        "no_traffic": True,
        "env_vars": ["RISKGATE_FAULT_RATE"],
        "url": "https://riskgate-ledger.dry-run.invalid",
        "tag_url": "https://canary---riskgate-ledger.dry-run.invalid",
        "previous_stable": None,
    }


def test_dry_run_traffic_changes(dry: CloudRun) -> None:
    assert dry.set_traffic("production", {"s-001": 80, "s-002": 20}, {"canary": "s-002"})["traffic"] == [
        {"revision": "s-001", "percent": 80, "tag": None},
        {"revision": "s-002", "percent": 20, "tag": "canary"},
    ]
    assert dry.promote("production", "s-002")["traffic"] == [
        {"revision": "s-002", "percent": 100, "tag": None}
    ]
    assert dry.shift_traffic("production", "s-002", 30) == {
        "dry_run": True,
        "action": "shift_traffic",
        "env": "production",
        "service": "riskgate-ledger",
        "revision": "s-002",
        "percent": 30,
        "traffic": None,
    }
    rollback = dry.rollback("production")
    assert (rollback["action"], rollback["to_revision"], rollback["dry_run"]) == ("rollback", None, True)


def test_dry_run_still_validates_inputs(dry: CloudRun) -> None:
    with pytest.raises(GcpError, match="add up to 100"):
        dry.set_traffic("production", {"s-001": 50})
    with pytest.raises(GcpError, match="invalid revision name"):
        dry.revision_metrics("production", "BAD", 5)
    with pytest.raises(GcpError, match="at least 1"):
        dry.revision_metrics("production", "s-001", 0)
    with pytest.raises(GcpError, match="image reference is required"):
        dry.deploy_revision("production", "")


def test_dry_run_rollback_uses_the_recorded_stable_revision(config: Config) -> None:
    ops = CloudRun(config, dry_run=True, environ={gcp.STABLE_REVISION_ENV: "riskgate-ledger-001"})
    assert ops.rollback("production")["to_revision"] == "riskgate-ledger-001"


def test_real_calls_need_a_project() -> None:
    ops = CloudRun(Config(), services_client=Exploding())
    with pytest.raises(GcpError, match="gcp.project_id is empty"):
        ops.get_service("production")


def test_module_functions_honour_dry_run(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert gcp.get_service("production", dry_run=True, config=config)["dry_run"] is True
    assert gcp.current_traffic("production", dry_run=True, config=config)["dry_run"] is True
    assert gcp.list_revisions("production", dry_run=True, config=config)[0]["dry_run"] is True
    assert (
        gcp.deploy_revision("staging", "img", dry_run=True, config=config)["service"]
        == "riskgate-ledger-staging"
    )
    assert (
        gcp.set_traffic("production", {"s-001": 100}, dry_run=True, config=config)["action"] == "set_traffic"
    )
    assert gcp.promote("production", "s-001", dry_run=True, config=config)["action"] == "promote"
    assert gcp.rollback("production", "s-001", dry_run=True, config=config)["to_revision"] == "s-001"
    assert gcp.revision_metrics("production", "s-001", 5, dry_run=True, config=config)["requests"] == 0
    monkeypatch.chdir(tmp_path)  # no config file: defaults
    assert gcp.get_service("ops", dry_run=True)["service"] == "riskgate-ops"


def test_access_token_dry_run_returns_none() -> None:
    assert gcp.access_token(dry_run=True) is None
