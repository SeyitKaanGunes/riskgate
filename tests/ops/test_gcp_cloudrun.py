"""CloudRun against fake Google clients that take and return the real ``run_v2`` / ``monitoring_v3`` types."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from riskgate.config import Config
from riskgate.ops import gcp
from riskgate.ops.gcp import CloudRun, GcpError

from .helpers import point, series

run_v2 = pytest.importorskip("google.cloud.run_v2")
monitoring_v3 = pytest.importorskip("google.cloud.monitoring_v3")
api_exceptions = pytest.importorskip("google.api_core.exceptions")

SERVICE = "projects/riskgate-demo/locations/us-central1/services/riskgate-ledger"
SERVICE_URL = "https://riskgate-ledger-123.us-central1.run.app"
REVISION = run_v2.TrafficTargetAllocationType.TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION
LATEST = run_v2.TrafficTargetAllocationType.TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST


def revision_path(name: str) -> str:
    return f"{SERVICE}/revisions/{name}"


def tag_url(tag: str) -> str:
    return f"https://{tag}---riskgate-ledger-123.us-central1.run.app"


def make_service(
    statuses: list[tuple[str, int, str]],
    *,
    latest: str = "riskgate-ledger-001",
    env: dict[str, str] | None = None,
) -> Any:
    container = run_v2.Container(
        image="old-image",
        env=[run_v2.EnvVar(name=k, value=v) for k, v in (env or {"RISKGATE_ENV": "production"}).items()],
    )
    service = run_v2.Service(
        name=SERVICE,
        uri=SERVICE_URL,
        latest_ready_revision=revision_path(latest),
        latest_created_revision=revision_path(latest),
        template=run_v2.RevisionTemplate(containers=[container]),
    )
    service.traffic_statuses = [
        run_v2.TrafficTargetStatus(
            type_=LATEST if revision == "LATEST" else REVISION,
            revision="" if revision == "LATEST" else revision,
            percent=percent,
            tag=tag,
            uri=tag_url(tag) if tag else "",
        )
        for revision, percent, tag in statuses
    ]
    return service


def copy(service: Any) -> Any:
    return run_v2.Service.deserialize(run_v2.Service.serialize(service))


class FakeOperation:
    def __init__(self, result: Any) -> None:
        self._result = result
        self.timeout: float | None = None

    def result(self, timeout: float | None = None) -> Any:
        self.timeout = timeout
        return self._result


class FakeServices:
    """Applies updates like Cloud Run would: traffic becomes traffic_statuses, a named template revision is ready."""

    def __init__(self, service: Any) -> None:
        self.service = service
        self.sent: list[Any] = []
        self.operations: list[FakeOperation] = []

    def get_service(self, name: str) -> Any:
        if name != self.service.name:
            raise api_exceptions.NotFound(f"service {name} not found")
        return copy(self.service)

    def update_service(self, request: Any) -> FakeOperation:
        sent = copy(request.service)
        self.sent.append(sent)
        updated = copy(sent)
        updated.traffic_statuses = [
            run_v2.TrafficTargetStatus(
                type_=t.type_,
                revision=t.revision,
                percent=t.percent,
                tag=t.tag,
                uri=tag_url(t.tag) if t.tag else "",
            )
            for t in sent.traffic
        ]
        if sent.template.revision:
            updated.latest_ready_revision = revision_path(sent.template.revision)
        self.service = updated
        operation = FakeOperation(updated)
        self.operations.append(operation)
        return operation

    def last_traffic(self) -> list[tuple[str, int, str]]:
        return [(t.revision, t.percent, t.tag) for t in self.sent[-1].traffic]


def cloud_run(config: Config, services: Any = None, **kwargs: Any) -> CloudRun:
    return CloudRun(
        config,
        services_client=services,
        environ=kwargs.pop("environ", {}),
        clock=lambda: 1_800_000_000.0,
        **kwargs,
    )


# --------------------------------------------------------------------------- reads


def test_get_service_describes_traffic(config: Config) -> None:
    services = FakeServices(make_service([("LATEST", 90, ""), ("riskgate-ledger-002", 10, "canary")]))
    info = cloud_run(config, services).get_service("production")
    assert info["service"] == "riskgate-ledger"
    assert info["uri"] == SERVICE_URL
    assert info["latest_ready_revision"] == "riskgate-ledger-001"
    assert info["traffic"] == [
        {"revision": "riskgate-ledger-001", "percent": 90, "tag": None, "uri": None, "latest": True},
        {
            "revision": "riskgate-ledger-002",
            "percent": 10,
            "tag": "canary",
            "uri": tag_url("canary"),
            "latest": False,
        },
    ]
    assert info["stable_revision"] == "riskgate-ledger-001"
    assert cloud_run(config, services).current_traffic("production") == {
        key: info[key] for key in ("env", "service", "uri", "traffic", "stable_revision")
    }


def test_list_revisions_sorts_newest_first_with_traffic_and_tags(config: Config) -> None:
    services = FakeServices(
        make_service([("riskgate-ledger-001", 90, ""), ("riskgate-ledger-002", 10, "canary")])
    )
    ready = run_v2.Condition(type_="Ready", state=run_v2.Condition.State.CONDITION_SUCCEEDED)
    failed = run_v2.Condition(type_="Ready", state=run_v2.Condition.State.CONDITION_FAILED)

    def revision(name: str, day: int, condition: Any) -> Any:
        return run_v2.Revision(
            name=revision_path(name),
            create_time=datetime(2026, 10, day, tzinfo=UTC),
            conditions=[condition],
            containers=[run_v2.Container(image=f"img:{name}")],
        )

    listed = [
        revision("riskgate-ledger-001", 8, ready),
        revision("riskgate-ledger-003", 10, failed),
        revision("riskgate-ledger-002", 9, ready),
    ]
    parents: list[str] = []

    class FakeRevisions:
        def list_revisions(self, parent: str) -> list[Any]:
            parents.append(parent)
            return listed

    ops = cloud_run(config, services, revisions_client=FakeRevisions())
    rows = ops.list_revisions("production", limit=2)
    assert parents == [SERVICE]
    assert rows == [
        {
            "name": "riskgate-ledger-003",
            "created": "2026-10-10T00:00:00+00:00",
            "ready": False,
            "image": "img:riskgate-ledger-003",
            "traffic_percent": 0,
            "tags": [],
        },
        {
            "name": "riskgate-ledger-002",
            "created": "2026-10-09T00:00:00+00:00",
            "ready": True,
            "image": "img:riskgate-ledger-002",
            "traffic_percent": 10,
            "tags": ["canary"],
        },
    ]


def test_revision_metrics_queries_cloud_monitoring_per_revision(config: Config) -> None:
    requests: list[dict[str, Any]] = []

    class FakeMetrics:
        def list_time_series(self, request: dict[str, Any]) -> list[Any]:
            requests.append(request)
            if gcp.REQUEST_COUNT_METRIC in request["filter"]:
                return [
                    series([point(int64=95)], response_code_class="2xx"),
                    series([point(int64=5)], response_code_class="5xx"),
                ]
            return [series([point(double=812.25)])]

    ops = cloud_run(config, metrics_client=FakeMetrics())
    assert ops.revision_metrics("production", "riskgate-ledger-002", 8) == {
        "requests": 100,
        "errors_5xx": 5,
        "error_ratio": 0.05,
        "p95_ms": 812.2,
    }
    counts, latency = requests
    assert counts["name"] == "projects/riskgate-demo"
    assert 'resource.labels.revision_name = "riskgate-ledger-002"' in counts["filter"]
    assert 'resource.labels.service_name = "riskgate-ledger"' in counts["filter"]
    assert counts["interval"].end_time.timestamp() == 1_800_000_000
    assert counts["interval"].start_time.timestamp() == 1_800_000_000 - 8 * 60
    reducer = monitoring_v3.Aggregation.Reducer
    assert counts["aggregation"].cross_series_reducer == reducer.REDUCE_SUM
    assert list(counts["aggregation"].group_by_fields) == ["metric.labels.response_code_class"]
    assert counts["aggregation"].per_series_aligner == monitoring_v3.Aggregation.Aligner.ALIGN_DELTA
    assert gcp.REQUEST_LATENCY_METRIC in latency["filter"]
    assert latency["aggregation"].cross_series_reducer == reducer.REDUCE_PERCENTILE_95


# --------------------------------------------------------------------------- deploys


def test_canary_deploy_pins_traffic_and_tags_the_new_revision(config: Config) -> None:
    services = FakeServices(
        make_service([("LATEST", 100, "")], env={"RISKGATE_ENV": "production", "RISKGATE_FAULT_RATE": "0.3"})
    )
    result = cloud_run(config, services).deploy_revision(
        "production",
        "registry/riskgate@sha256:abc",
        tag="canary",
        no_traffic=True,
        env_vars={"RISKGATE_VERSION": "1.2.0"},
        revision_suffix="p42",
    )
    sent = services.sent[-1]
    assert sent.template.revision == "riskgate-ledger-p42"
    assert sent.template.containers[0].image == "registry/riskgate@sha256:abc"
    # the previous canary's fault rate is not inherited
    assert {(v.name, v.value) for v in sent.template.containers[0].env} == {
        ("RISKGATE_ENV", "production"),
        ("RISKGATE_VERSION", "1.2.0"),
    }
    assert services.last_traffic() == [("riskgate-ledger-001", 100, ""), ("riskgate-ledger-p42", 0, "canary")]
    assert all(t.type_ == REVISION for t in sent.traffic)
    assert services.operations[-1].timeout == gcp.OPERATION_TIMEOUT_SECONDS
    assert result["revision"] == "riskgate-ledger-p42"
    assert result["url"] == SERVICE_URL
    assert result["tag_url"] == tag_url("canary")
    assert result["previous_stable"] == "riskgate-ledger-001"


def test_chaos_fault_rate_is_set_on_the_canary_only_when_asked(config: Config) -> None:
    services = FakeServices(make_service([("riskgate-ledger-001", 100, "")]))
    cloud_run(config, services).deploy_revision(
        "production", "img", tag="canary", no_traffic=True, env_vars={"RISKGATE_FAULT_RATE": "0.4"}
    )
    env = {v.name: v.value for v in services.sent[-1].template.containers[0].env}
    assert env["RISKGATE_FAULT_RATE"] == "0.4"
    assert services.sent[-1].template.revision == "riskgate-ledger-r20270115-080000"


def test_full_deploy_moves_all_traffic_and_keeps_other_tags(config: Config) -> None:
    services = FakeServices(
        make_service([("riskgate-ledger-001", 100, ""), ("riskgate-ledger-000", 0, "blue")])
    )
    result = cloud_run(config, services).deploy_revision("production", "img", revision_suffix="p43")
    assert services.last_traffic() == [("riskgate-ledger-p43", 100, ""), ("riskgate-ledger-000", 0, "blue")]
    assert result["tag_url"] is None
    assert result["previous_stable"] == "riskgate-ledger-001"


def test_canary_deploy_moves_an_existing_canary_tag(config: Config) -> None:
    services = FakeServices(
        make_service([("riskgate-ledger-001", 100, ""), ("riskgate-ledger-002", 0, "canary")])
    )
    cloud_run(config, services).deploy_revision(
        "production", "img", tag="canary", no_traffic=True, revision_suffix="p44"
    )
    assert services.last_traffic() == [("riskgate-ledger-001", 100, ""), ("riskgate-ledger-p44", 0, "canary")]


def test_tag_url_is_derived_when_cloud_run_does_not_report_it(config: Config) -> None:
    services = FakeServices(make_service([("riskgate-ledger-001", 100, "")]))
    apply = services.update_service

    def without_uris(request: Any) -> FakeOperation:
        operation = apply(request)
        for status in operation.result().traffic_statuses:
            status.uri = ""
        return operation

    services.update_service = without_uris  # type: ignore[method-assign]
    result = cloud_run(config, services).deploy_revision("production", "img", tag="canary", no_traffic=True)
    assert [status.uri for status in services.service.traffic_statuses] == ["", ""]
    assert result["tag_url"] == tag_url("canary")


def test_canary_deploy_needs_a_serving_revision(config: Config) -> None:
    services = FakeServices(make_service([]))
    with pytest.raises(GcpError, match="deploy once without a canary first"):
        cloud_run(config, services).deploy_revision("production", "img", tag="canary", no_traffic=True)


def test_deploy_needs_a_container(config: Config) -> None:
    service = make_service([("riskgate-ledger-001", 100, "")])
    service.template = run_v2.RevisionTemplate()
    with pytest.raises(GcpError, match="has no container"):
        cloud_run(config, FakeServices(service)).deploy_revision("production", "img")


# --------------------------------------------------------------------------- traffic changes


def test_set_traffic_pins_the_split_and_keeps_tags(config: Config) -> None:
    services = FakeServices(make_service([("LATEST", 100, ""), ("riskgate-ledger-002", 0, "canary")]))
    result = cloud_run(config, services).set_traffic(
        "production", {"riskgate-ledger-001": 70, "riskgate-ledger-002": 30}
    )
    assert services.last_traffic() == [("riskgate-ledger-001", 70, ""), ("riskgate-ledger-002", 30, "canary")]
    assert result["before"][0]["latest"] is True
    assert [(e["revision"], e["percent"]) for e in result["traffic"]] == [
        ("riskgate-ledger-001", 70),
        ("riskgate-ledger-002", 30),
    ]


def test_shift_traffic_gives_the_rest_to_the_stable_revision(config: Config) -> None:
    services = FakeServices(
        make_service([("riskgate-ledger-001", 100, ""), ("riskgate-ledger-002", 0, "canary")])
    )
    result = cloud_run(config, services).shift_traffic("production", "riskgate-ledger-002", 25)
    assert services.last_traffic() == [("riskgate-ledger-001", 75, ""), ("riskgate-ledger-002", 25, "canary")]
    assert (result["action"], result["revision"], result["percent"]) == (
        "shift_traffic",
        "riskgate-ledger-002",
        25,
    )


def test_promote_sends_everything_to_the_revision_and_drops_the_canary_tag(config: Config) -> None:
    services = FakeServices(
        make_service([("riskgate-ledger-001", 75, ""), ("riskgate-ledger-002", 25, "canary")])
    )
    cloud_run(config, services).promote("production", "riskgate-ledger-002")
    assert services.last_traffic() == [("riskgate-ledger-002", 100, "")]


def test_rollback_defaults_to_the_largest_non_canary_revision(config: Config) -> None:
    services = FakeServices(
        make_service([("riskgate-ledger-001", 75, ""), ("riskgate-ledger-002", 25, "canary")])
    )
    result = cloud_run(config, services).rollback("production")
    assert services.last_traffic() == [("riskgate-ledger-001", 100, "")]
    assert result["to_revision"] == "riskgate-ledger-001"
    assert result["before"][1]["tag"] == "canary"


def test_rollback_prefers_the_recorded_stable_revision_then_an_explicit_target(config: Config) -> None:
    statuses = [("riskgate-ledger-002", 100, "")]  # canary already promoted
    hinted = FakeServices(make_service(statuses))
    environ = {gcp.STABLE_REVISION_ENV: "riskgate-ledger-001"}
    assert (
        cloud_run(config, hinted, environ=environ).rollback("production")["to_revision"]
        == "riskgate-ledger-001"
    )
    explicit = FakeServices(make_service(statuses))
    result = cloud_run(config, explicit, environ=environ).rollback("production", "riskgate-ledger-000")
    assert result["to_revision"] == "riskgate-ledger-000"
    assert explicit.last_traffic() == [("riskgate-ledger-000", 100, "")]


def test_rollback_without_any_target_fails_clearly(config: Config) -> None:
    services = FakeServices(make_service([("riskgate-ledger-002", 100, "canary")]))
    with pytest.raises(GcpError, match="no rollback target"):
        cloud_run(config, services).rollback("production")
    assert services.sent == []


# --------------------------------------------------------------------------- errors


def test_google_api_errors_become_gcp_errors(config: Config) -> None:
    class Denied:
        def get_service(self, name: str) -> Any:
            raise api_exceptions.PermissionDenied("caller lacks run.services.get")

    with pytest.raises(GcpError, match=r"reading service .*riskgate-ledger failed: 403 caller lacks"):
        cloud_run(config, Denied()).get_service("production")


def test_operation_timeouts_become_gcp_errors(config: Config) -> None:
    services = FakeServices(make_service([("riskgate-ledger-001", 100, "")]))

    class Stuck(FakeOperation):
        def result(self, timeout: float | None = None) -> Any:
            raise TimeoutError("operation did not finish")

    services.update_service = lambda request: Stuck(None)  # type: ignore[method-assign]
    with pytest.raises(GcpError, match="waiting for service .* failed: operation did not finish"):
        cloud_run(config, services).promote("production", "riskgate-ledger-001")


def test_access_token_uses_application_default_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    google_auth = pytest.importorskip("google.auth")
    requested_scopes: list[list[str]] = []

    class Credentials:
        token: str | None = None

        def refresh(self, request: Any) -> None:
            self.token = "ya29.test-token"

    def default(scopes: list[str]) -> tuple[Credentials, str]:
        requested_scopes.append(scopes)
        return Credentials(), "riskgate-demo"

    monkeypatch.setattr(google_auth, "default", default)
    assert gcp.access_token() == "ya29.test-token"
    assert requested_scopes == [[gcp.CLOUD_PLATFORM_SCOPE]]


def test_access_token_reports_missing_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    google_auth = pytest.importorskip("google.auth")
    from google.auth import exceptions as auth_exceptions

    def default(scopes: list[str]) -> Any:
        raise auth_exceptions.DefaultCredentialsError("no ADC found")

    monkeypatch.setattr(google_auth, "default", default)
    with pytest.raises(GcpError, match="loading Application Default Credentials failed: no ADC found"):
        gcp.access_token()


def test_series_helpers_accept_proto_time_series() -> None:
    ts = monitoring_v3.TimeSeries(
        metric={"type": gcp.REQUEST_COUNT_METRIC, "labels": {"response_code_class": "5xx"}},
        points=[{"value": {"int64_value": 7}}],
    )
    assert gcp.sum_request_counts([ts]) == (7, 7)
    assert gcp.max_point([SimpleNamespace(points=[])]) is None
