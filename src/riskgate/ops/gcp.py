"""Cloud Run (Admin API v2) and Cloud Monitoring helpers: canary deploys, traffic, rollback and revision metrics.

The Google client libraries (the ``gcp`` extra) are imported lazily, so this module imports and runs in
dry-run mode without them. In dry-run mode no function contacts Google Cloud: each one returns a
description of what it would do, shaped like its real result and marked ``"dry_run": True``.

Traffic is always pinned to explicit revisions. A ``LATEST`` allocation is resolved to the latest ready
revision first, which is what ``gcloud run deploy --no-traffic`` does, so a new revision never receives
traffic implicitly.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from riskgate.config import Config, load_config

log = logging.getLogger(__name__)

ENVIRONMENTS = ("staging", "production", "ops")
CANARY_TAG = "canary"
STABLE_REVISION_ENV = "RISKGATE_STABLE_REVISION"
# Variables that describe one revision only; a new revision never inherits them from the previous one.
# Without this, the chaos fault rate of a rolled-back canary would leak into the next deploy.
REVISION_SCOPED_ENV_VARS = frozenset({"RISKGATE_FAULT_RATE"})
REQUEST_COUNT_METRIC = "run.googleapis.com/request_count"
REQUEST_LATENCY_METRIC = "run.googleapis.com/request_latencies"
CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
OPERATION_TIMEOUT_SECONDS = 600
MAX_NAME_LENGTH = 63

# Cloud Run resource names are DNS labels. Checking them also keeps Monitoring filters injection-free.
_NAME_RE = re.compile(r"^[a-z](?:[-a-z0-9]*[a-z0-9])?$")
_SUFFIX_RE = re.compile(r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")

TrafficEntry = dict[str, Any]


class GcpError(RuntimeError):
    """A Cloud Run or Cloud Monitoring operation failed or cannot be performed."""


# --------------------------------------------------------------------------- pure helpers


def service_name(config: Config, env: str) -> str:
    """The Cloud Run service name for an environment (``staging``, ``production`` or ``ops``)."""
    if env not in ENVIRONMENTS:
        raise GcpError(f"unknown environment {env!r}; expected one of {', '.join(ENVIRONMENTS)}")
    name = getattr(config.services, env)
    if not name:
        raise GcpError(f"services.{env} is empty in the RiskGate config")
    return name


def short_name(resource: str) -> str:
    """``projects/p/locations/l/services/s/revisions/r`` -> ``r``."""
    return resource.rsplit("/", 1)[-1]


def check_name(name: str, what: str = "revision name") -> str:
    """Validate a Cloud Run service or revision name (a DNS label of at most 63 characters) and return it."""
    if len(name) > MAX_NAME_LENGTH or not _NAME_RE.match(name):
        raise GcpError(
            f"invalid {what} {name!r}: use lowercase letters, digits and dashes, "
            f"start with a letter, at most {MAX_NAME_LENGTH} characters"
        )
    return name


def revision_name(service: str, suffix: str) -> str:
    """The name of a new revision: ``<service>-<suffix>``, as ``gcloud run deploy --revision-suffix`` builds it."""
    if not _SUFFIX_RE.match(suffix):
        raise GcpError(f"invalid revision suffix {suffix!r}: use lowercase letters, digits and dashes")
    return check_name(f"{service}-{suffix}")


def default_revision_suffix(now: float) -> str:
    """A time-based revision suffix such as ``r20261010-120000`` (UTC)."""
    return datetime.fromtimestamp(now, UTC).strftime("r%Y%m%d-%H%M%S")


def tag_url(service_uri: str, tag: str) -> str:
    """A traffic tag's URL: Cloud Run serves tag ``t`` of ``https://host`` at ``https://t---host``."""
    parts = urlsplit(service_uri)
    return f"{parts.scheme}://{tag}---{parts.netloc}"


def _is_latest_allocation(allocation_type: Any) -> bool:
    name = getattr(allocation_type, "name", allocation_type)
    return str(name).endswith("_LATEST")


def traffic_entries(statuses: Iterable[Any], latest_ready_revision: str) -> list[TrafficEntry]:
    """Normalize Cloud Run ``traffic_statuses`` into plain dicts.

    Each entry is ``{"revision", "percent", "tag", "uri", "latest"}``; an allocation to ``LATEST`` is resolved
    to the latest ready revision and flagged ``latest``.
    """
    entries: list[TrafficEntry] = []
    for status in statuses:
        latest = _is_latest_allocation(status.type_)
        revision = short_name(status.revision) if status.revision else latest_ready_revision
        entries.append(
            {
                "revision": revision,
                "percent": int(status.percent),
                "tag": status.tag or None,
                "uri": status.uri or None,
                "latest": latest,
            }
        )
    return entries


def revision_percentages(entries: Iterable[TrafficEntry]) -> dict[str, int]:
    """Total traffic percent per revision (a revision can appear in several entries)."""
    shares: dict[str, int] = {}
    for entry in entries:
        shares[entry["revision"]] = shares.get(entry["revision"], 0) + entry["percent"]
    return shares


def current_tags(entries: Iterable[TrafficEntry]) -> dict[str, str]:
    """Tag -> revision for every tagged traffic entry."""
    return {entry["tag"]: entry["revision"] for entry in entries if entry["tag"]}


def merge_tags(existing: Mapping[str, str], changes: Mapping[str, str | None]) -> dict[str, str]:
    """Apply tag changes (tag -> revision, or ``None`` to remove the tag) to the existing tags."""
    tags = dict(existing)
    for tag, revision in changes.items():
        if revision is None:
            tags.pop(tag, None)
        else:
            tags[tag] = revision
    return tags


def serving_revisions(entries: Iterable[TrafficEntry]) -> list[str]:
    """Revisions that receive traffic: a share of the service URL, or a tag URL (such as the canary)."""
    return sorted({entry["revision"] for entry in entries if entry["percent"] > 0 or entry["tag"]})


def stable_revision(entries: Iterable[TrafficEntry], *, canary_tag: str = CANARY_TAG) -> str | None:
    """The revision with the largest traffic share that is not tagged canary (ties go to the newer name)."""
    entries = list(entries)
    canary = {entry["revision"] for entry in entries if entry["tag"] == canary_tag}
    shares = {
        revision: percent
        for revision, percent in revision_percentages(entries).items()
        if percent > 0 and revision not in canary
    }
    if not shares:
        return None
    return max(shares, key=lambda revision: (shares[revision], revision))


def rollback_target(
    entries: Iterable[TrafficEntry], *, requested: str | None = None, stable_hint: str | None = None
) -> str:
    """Pick the rollback target: the requested revision, else the recorded stable one, else :func:`stable_revision`."""
    target = requested or stable_hint or stable_revision(entries)
    if not target:
        raise GcpError(
            "no rollback target: no revision outside the canary serves traffic; "
            f"pass a target revision or set {STABLE_REVISION_ENV}"
        )
    return check_name(target)


def validate_split(split: Mapping[str, int]) -> None:
    """A traffic split maps revisions to whole percents in [0, 100] that add up to 100."""
    for revision, percent in split.items():
        check_name(revision)
        if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
            raise GcpError(f"traffic percent for {revision} must be an integer in [0, 100], got {percent!r}")
    total = sum(split.values())
    if total != 100:
        raise GcpError(f"traffic percentages must add up to 100, got {total}")


def distribute(total: int, weights: Mapping[str, int]) -> dict[str, int]:
    """Split ``total`` proportionally to positive ``weights``, rounding by largest remainder (exact sum)."""
    weight_sum = sum(weights.values())
    if total <= 0 or weight_sum <= 0:
        return {}
    exact = {key: total * weight / weight_sum for key, weight in weights.items()}
    shares = {key: int(value) for key, value in exact.items()}
    leftover = total - sum(shares.values())
    for key in sorted(exact, key=lambda k: (shares[k] - exact[k], k))[:leftover]:
        shares[key] += 1
    return {key: share for key, share in shares.items() if share > 0}


def shift_split(
    entries: Iterable[TrafficEntry], revision: str, percent: int, *, fallback: str | None = None
) -> dict[str, int]:
    """The split after giving ``revision`` ``percent`` of traffic.

    The remainder is spread over the other serving revisions in proportion to their current share, like
    ``gcloud run services update-traffic --to-revisions``. When no other revision serves traffic, it goes to
    ``fallback`` (the recorded stable revision).
    """
    if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
        raise GcpError(f"percent must be an integer in [0, 100], got {percent!r}")
    others = {rev: pct for rev, pct in revision_percentages(entries).items() if rev != revision and pct > 0}
    remainder = 100 - percent
    if remainder and not others:
        if not fallback or fallback == revision:
            raise GcpError(
                f"no other revision serves traffic, so the remaining {remainder}% has nowhere to go; "
                f"use percent 100 or set {STABLE_REVISION_ENV}"
            )
        others = {fallback: 1}
    split = {revision: percent} if percent else {}
    split.update(distribute(remainder, others))
    return split


def build_traffic(split: Mapping[str, int], tags: Mapping[str, str]) -> list[dict[str, Any]]:
    """Traffic targets for ``split`` (revision -> percent) and ``tags`` (tag -> revision).

    A revision's first tag rides on its traffic entry; any other tag gets its own 0% entry, so tag URLs keep
    working for revisions without traffic.
    """
    validate_split(split)
    targets = [
        {"revision": revision, "percent": percent, "tag": None}
        for revision, percent in sorted(split.items())
        if percent > 0
    ]
    by_revision = {target["revision"]: target for target in targets}
    for tag, revision in sorted(tags.items()):
        target = by_revision.get(revision)
        if target is not None and target["tag"] is None:
            target["tag"] = tag
        else:
            targets.append({"revision": check_name(revision), "percent": 0, "tag": tag})
    return targets


def inherited_env(existing: Iterable[Any], updates: Mapping[str, str]) -> list[Any]:
    """The previous revision's env vars that a new revision keeps: all but overridden and revision-scoped ones."""
    return [var for var in existing if var.name not in updates and var.name not in REVISION_SCOPED_ENV_VARS]


def metric_filter(metric_type: str, *, service: str, revision: str, region: str) -> str:
    """A Cloud Monitoring filter for one Cloud Run revision."""
    check_name(service, "service name")
    check_name(revision)
    return (
        f'metric.type = "{metric_type}" AND resource.type = "cloud_run_revision" '
        f'AND resource.labels.service_name = "{service}" '
        f'AND resource.labels.revision_name = "{revision}" '
        f'AND resource.labels.location = "{region}"'
    )


def sum_request_counts(series: Iterable[Any]) -> tuple[int, int]:
    """(requests, 5xx errors) from ``request_count`` time series grouped by ``response_code_class``."""
    requests = errors = 0
    for ts in series:
        count = sum(int(point.value.int64_value) for point in ts.points)
        requests += count
        if ts.metric.labels.get("response_code_class") == "5xx":
            errors += count
    return requests, errors


def max_point(series: Iterable[Any]) -> float | None:
    """The largest double value over all points (the conservative p95 when a window spans two points)."""
    values = [float(point.value.double_value) for ts in series for point in ts.points]
    return max(values) if values else None


def summarize_metrics(requests: int, errors: int, p95_ms: float | None) -> dict[str, Any]:
    return {
        "requests": requests,
        "errors_5xx": errors,
        "error_ratio": round(errors / requests, 4) if requests else 0.0,
        "p95_ms": round(p95_ms, 1) if p95_ms is not None else None,
    }


# --------------------------------------------------------------------------- Google client plumbing


def _run_v2() -> Any:
    try:
        from google.cloud import run_v2
    except ImportError as exc:
        raise GcpError("google-cloud-run is not installed; install riskgate with the 'gcp' extra") from exc
    return run_v2


def _monitoring_v3() -> Any:
    try:
        from google.cloud import monitoring_v3
    except ImportError as exc:
        raise GcpError(
            "google-cloud-monitoring is not installed; install riskgate with the 'gcp' extra"
        ) from exc
    return monitoring_v3


def _call(what: str, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """Run a Google API call and turn its failures into :class:`GcpError`."""
    from google.api_core import exceptions as api_exceptions
    from google.auth import exceptions as auth_exceptions

    try:
        return fn(*args, **kwargs)
    except (api_exceptions.GoogleAPIError, auth_exceptions.GoogleAuthError, TimeoutError) as exc:
        raise GcpError(f"{what} failed: {exc}") from exc


def _to_targets(run_v2: Any, plan: Iterable[Mapping[str, Any]]) -> list[Any]:
    revision_type = run_v2.TrafficTargetAllocationType.TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION
    return [
        run_v2.TrafficTarget(
            type_=revision_type,
            revision=target["revision"],
            percent=target["percent"],
            tag=target["tag"] or "",
        )
        for target in plan
    ]


def _created(revision: Any) -> datetime:
    created = revision.create_time
    return created if isinstance(created, datetime) else datetime.min.replace(tzinfo=UTC)


def _is_ready(revision: Any) -> bool:
    return any(
        condition.type_ == "Ready"
        and getattr(condition.state, "name", condition.state) == "CONDITION_SUCCEEDED"
        for condition in revision.conditions
    )


def _revision_info(revision: Any, shares: Mapping[str, int], tags: Mapping[str, list[str]]) -> dict[str, Any]:
    name = short_name(revision.name)
    created = revision.create_time
    return {
        "name": name,
        "created": created.isoformat() if isinstance(created, datetime) else None,
        "ready": _is_ready(revision),
        "image": revision.containers[0].image if revision.containers else None,
        "traffic_percent": shares.get(name, 0),
        "tags": sorted(tags.get(name, [])),
    }


# --------------------------------------------------------------------------- operations


class CloudRun:
    """Cloud Run and Cloud Monitoring operations for the services named in the RiskGate config.

    Google clients are created on first use; tests and callers may inject their own.
    """

    def __init__(
        self,
        config: Config,
        *,
        dry_run: bool = False,
        environ: Mapping[str, str] | None = None,
        services_client: Any = None,
        revisions_client: Any = None,
        metrics_client: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.dry_run = dry_run
        self._environ = os.environ if environ is None else environ
        self._services_client = services_client
        self._revisions_client = revisions_client
        self._metrics_client = metrics_client
        self._clock = clock

    # ---- reads

    def get_service(self, env: str) -> dict[str, Any]:
        """Service URL, latest revisions, traffic entries and the stable revision."""
        if self.dry_run:
            return self._dry_service(env)
        return self._describe(env, self._get(env))

    def current_traffic(self, env: str) -> dict[str, Any]:
        """The traffic split (see :func:`traffic_entries`) and the stable revision."""
        info = self.get_service(env)
        keys = ("env", "service", "uri", "traffic", "stable_revision", "dry_run")
        return {key: info[key] for key in keys if key in info}

    def list_revisions(self, env: str, limit: int = 10) -> list[dict[str, Any]]:
        """The newest revisions with readiness, image, traffic percent and tags."""
        if self.dry_run:
            info = self._dry_service(env)
            name = info["latest_ready_revision"]
            return [
                {
                    "name": name,
                    "created": None,
                    "ready": True,
                    "image": None,
                    "traffic_percent": 100,
                    "tags": [],
                    "dry_run": True,
                }
            ]
        path = self._service_path(env)
        info = self._describe(env, self._get(env))
        shares = revision_percentages(info["traffic"])
        tags: dict[str, list[str]] = {}
        for tag, revision in current_tags(info["traffic"]).items():
            tags.setdefault(revision, []).append(tag)
        client = self._revisions()
        revisions = _call("listing revisions", lambda: list(client.list_revisions(parent=path)))
        revisions.sort(key=_created, reverse=True)
        return [_revision_info(revision, shares, tags) for revision in revisions[: max(limit, 0)]]

    def revision_metrics(self, env: str, revision: str, minutes: int) -> dict[str, Any]:
        """Requests, 5xx errors, error ratio and p95 latency (ms) of one revision over the last ``minutes``.

        Cloud Run metrics are sampled every 60 s and become visible up to 120 s later.
        """
        check_name(revision)
        if minutes < 1:
            raise GcpError(f"minutes must be at least 1, got {minutes}")
        if self.dry_run:
            self._log_dry("read metrics of", env, revision=revision, minutes=minutes)
            return summarize_metrics(0, 0, None) | {"dry_run": True}
        monitoring_v3 = _monitoring_v3()
        project = self._project()
        service = service_name(self.config, env)
        now = int(self._clock())
        interval = monitoring_v3.TimeInterval(
            {"end_time": {"seconds": now}, "start_time": {"seconds": now - minutes * 60}}
        )
        aggregation = monitoring_v3.Aggregation
        window = {"seconds": minutes * 60}

        def query(metric: str, reducer: Any, group_by: list[str]) -> list[Any]:
            request = {
                "name": f"projects/{project}",
                "filter": metric_filter(
                    metric, service=service, revision=revision, region=self.config.gcp.region
                ),
                "interval": interval,
                "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL,
                "aggregation": aggregation(
                    {
                        "alignment_period": window,
                        "per_series_aligner": aggregation.Aligner.ALIGN_DELTA,
                        "cross_series_reducer": reducer,
                        "group_by_fields": group_by,
                    }
                ),
            }
            client = self._metrics()
            return _call(f"querying {metric}", lambda: list(client.list_time_series(request=request)))

        counts = query(
            REQUEST_COUNT_METRIC, aggregation.Reducer.REDUCE_SUM, ["metric.labels.response_code_class"]
        )
        latencies = query(REQUEST_LATENCY_METRIC, aggregation.Reducer.REDUCE_PERCENTILE_95, [])
        requests, errors = sum_request_counts(counts)
        return summarize_metrics(requests, errors, max_point(latencies))

    # ---- writes

    def deploy_revision(
        self,
        env: str,
        image: str,
        *,
        tag: str | None = None,
        no_traffic: bool = False,
        env_vars: Mapping[str, str] | None = None,
        revision_suffix: str | None = None,
    ) -> dict[str, Any]:
        """Create a revision running ``image``.

        With ``no_traffic`` the current split is kept (pinned) and the revision is reachable only through its
        ``tag`` URL; otherwise it gets 100%. Returns ``revision``, ``url`` (service URL), ``tag_url`` and
        ``previous_stable`` (the stable revision before the deploy, i.e. the rollback target).
        """
        if not image:
            raise GcpError("an image reference is required")
        updates = dict(env_vars or {})
        name = service_name(self.config, env)
        revision = revision_name(name, revision_suffix or default_revision_suffix(self._clock()))
        if self.dry_run:
            self._log_dry("deploy", env, revision=revision, image=image, tag=tag, no_traffic=no_traffic)
            return {
                "dry_run": True,
                "action": "deploy_revision",
                "env": env,
                "service": name,
                "image": image,
                "revision": revision,
                "tag": tag,
                "no_traffic": no_traffic,
                "env_vars": sorted(updates),
                "url": f"https://{name}.dry-run.invalid",
                "tag_url": tag_url(f"https://{name}.dry-run.invalid", tag) if tag else None,
                "previous_stable": None,
            }
        run_v2 = _run_v2()
        svc = self._get(env)
        entries = self._describe(env, svc)["traffic"]
        if not svc.template.containers:
            raise GcpError(f"service {name} has no container in its template")
        container = svc.template.containers[0]
        container.image = image
        container.env = [
            *inherited_env(container.env, updates),
            *(run_v2.EnvVar(name=key, value=value) for key, value in sorted(updates.items())),
        ]
        svc.template.revision = revision
        if no_traffic:
            split = {rev: pct for rev, pct in revision_percentages(entries).items() if pct > 0}
            if not split:
                raise GcpError(f"no revision of {name} serves traffic; deploy once without a canary first")
        else:
            split = {revision: 100}
        tags = merge_tags(current_tags(entries), {tag: revision} if tag else {})
        svc.traffic = _to_targets(run_v2, build_traffic(split, tags))
        updated = self._update(svc)
        after = self._describe(env, updated)["traffic"]
        service_uri = updated.uri or svc.uri
        revision_url = None
        if tag:
            reported = next((entry["uri"] for entry in after if entry["tag"] == tag), None)
            revision_url = reported or tag_url(service_uri, tag)
        return {
            "env": env,
            "service": name,
            "image": image,
            "revision": revision,
            "url": service_uri,
            "tag_url": revision_url,
            "previous_stable": stable_revision(entries),
            "traffic": after,
        }

    def set_traffic(
        self, env: str, splits: Mapping[str, int], tags: Mapping[str, str | None] | None = None
    ) -> dict[str, Any]:
        """Pin traffic to ``splits`` (revision -> percent, summing to 100).

        ``tags`` maps tag -> revision to add or move a tag, or -> ``None`` to remove it; other tags are kept.
        """
        tag_changes = dict(tags or {})
        if self.dry_run:
            added = {tag: rev for tag, rev in tag_changes.items() if rev}
            return self._dry_traffic("set_traffic", env, build_traffic(splits, added))
        return self._change_traffic("set_traffic", env, lambda _entries: dict(splits), tag_changes)

    def shift_traffic(self, env: str, revision: str, percent: int) -> dict[str, Any]:
        """Give ``revision`` ``percent`` of traffic; the other serving revisions share the rest (:func:`shift_split`)."""
        check_name(revision)
        if self.dry_run:
            return self._dry_traffic("shift_traffic", env, None, revision=revision, percent=percent)
        fallback = self._environ.get(STABLE_REVISION_ENV) or None
        return self._change_traffic(
            "shift_traffic",
            env,
            lambda entries: shift_split(entries, revision, percent, fallback=fallback),
            {},
            revision=revision,
            percent=percent,
        )

    def promote(self, env: str, revision: str) -> dict[str, Any]:
        """Send 100% of traffic to ``revision`` and drop the canary tag."""
        if self.dry_run:
            return self._dry_traffic("promote", env, build_traffic({revision: 100}, {}), revision=revision)
        return self._change_traffic(
            "promote", env, lambda _entries: {revision: 100}, {CANARY_TAG: None}, revision=revision
        )

    def rollback(self, env: str, to_revision: str | None = None) -> dict[str, Any]:
        """Send 100% of traffic back to ``to_revision``, or else to the stable revision, and drop the canary tag.

        Without a target, the stable revision is ``RISKGATE_STABLE_REVISION`` when set (recorded at deploy
        time), else the revision with the largest traffic that is not tagged canary.
        """
        hint = self._environ.get(STABLE_REVISION_ENV) or None
        if self.dry_run:
            return self._dry_traffic("rollback", env, None, to_revision=to_revision or hint)
        chosen: dict[str, str] = {}

        def plan(entries: list[TrafficEntry]) -> dict[str, int]:
            chosen["target"] = rollback_target(entries, requested=to_revision, stable_hint=hint)
            return {chosen["target"]: 100}

        result = self._change_traffic("rollback", env, plan, {CANARY_TAG: None})
        return result | {"to_revision": chosen["target"]}

    # ---- internals

    def _change_traffic(
        self,
        action: str,
        env: str,
        plan: Callable[[list[TrafficEntry]], dict[str, int]],
        tag_changes: Mapping[str, str | None],
        **details: Any,
    ) -> dict[str, Any]:
        run_v2 = _run_v2()
        svc = self._get(env)
        before = self._describe(env, svc)["traffic"]
        split = plan(before)
        tags = merge_tags(current_tags(before), tag_changes)
        svc.traffic = _to_targets(run_v2, build_traffic(split, tags))
        updated = self._update(svc)
        return {
            "action": action,
            "env": env,
            "service": service_name(self.config, env),
            **details,
            "before": before,
            "traffic": self._describe(env, updated)["traffic"],
        }

    def _dry_traffic(
        self, action: str, env: str, traffic: list[dict[str, Any]] | None, **details: Any
    ) -> dict[str, Any]:
        """The dry-run result of a traffic change; ``traffic`` is None when it depends on the live split."""
        self._log_dry(action.replace("_", " "), env, **details)
        return {
            "dry_run": True,
            "action": action,
            "env": env,
            "service": service_name(self.config, env),
            **details,
            "traffic": traffic,
        }

    def _project(self) -> str:
        project = self.config.gcp.project_id
        if not project:
            raise GcpError("gcp.project_id is empty: set it in .riskgate/config.yml or RISKGATE_GCP_PROJECT")
        return project

    def _service_path(self, env: str) -> str:
        return (
            f"projects/{self._project()}/locations/{self.config.gcp.region}/services/"
            f"{service_name(self.config, env)}"
        )

    def _services(self) -> Any:
        if self._services_client is None:
            self._services_client = _call("creating the Cloud Run services client", _run_v2().ServicesClient)
        return self._services_client

    def _revisions(self) -> Any:
        if self._revisions_client is None:
            self._revisions_client = _call(
                "creating the Cloud Run revisions client", _run_v2().RevisionsClient
            )
        return self._revisions_client

    def _metrics(self) -> Any:
        if self._metrics_client is None:
            self._metrics_client = _call(
                "creating the Cloud Monitoring client", _monitoring_v3().MetricServiceClient
            )
        return self._metrics_client

    def _get(self, env: str) -> Any:
        path = self._service_path(env)
        return _call(f"reading service {path}", self._services().get_service, name=path)

    def _update(self, svc: Any) -> Any:
        run_v2 = _run_v2()
        operation = _call(
            f"updating service {svc.name}",
            self._services().update_service,
            request=run_v2.UpdateServiceRequest(service=svc),
        )
        return _call(f"waiting for service {svc.name}", operation.result, timeout=OPERATION_TIMEOUT_SECONDS)

    def _describe(self, env: str, svc: Any) -> dict[str, Any]:
        latest_ready = short_name(svc.latest_ready_revision) if svc.latest_ready_revision else ""
        entries = traffic_entries(svc.traffic_statuses, latest_ready)
        return {
            "env": env,
            "service": short_name(svc.name),
            "uri": svc.uri or None,
            "latest_ready_revision": latest_ready or None,
            "latest_created_revision": short_name(svc.latest_created_revision)
            if svc.latest_created_revision
            else None,
            "traffic": entries,
            "stable_revision": stable_revision(entries),
        }

    def _dry_service(self, env: str) -> dict[str, Any]:
        name = service_name(self.config, env)
        revision = f"{name}-dry-run"
        entry = {"revision": revision, "percent": 100, "tag": None, "uri": None, "latest": True}
        return {
            "env": env,
            "service": name,
            "uri": f"https://{name}.dry-run.invalid",
            "latest_ready_revision": revision,
            "latest_created_revision": revision,
            "traffic": [entry],
            "stable_revision": revision,
            "dry_run": True,
        }

    def _log_dry(self, action: str, env: str, **details: Any) -> None:
        shown = ", ".join(f"{key}={value}" for key, value in details.items() if value is not None)
        log.info(
            "dry-run: would %s %s%s", action, service_name(self.config, env), f" ({shown})" if shown else ""
        )


def access_token(*, dry_run: bool = False) -> str | None:
    """A Google OAuth access token from Application Default Credentials.

    ADC covers a Workload Identity Federation credential file (``GOOGLE_APPLICATION_CREDENTIALS`` pointing to
    an ``external_account`` config) as well as the Cloud Run metadata server. Dry-run returns ``None``.
    """
    if dry_run:
        log.info("dry-run: would fetch a Google access token from Application Default Credentials")
        return None
    try:
        import google.auth
        from google.auth.transport.requests import Request
    except ImportError as exc:
        raise GcpError("google-auth is not installed; install riskgate with the 'gcp' extra") from exc
    credentials, _project = _call(
        "loading Application Default Credentials", google.auth.default, scopes=[CLOUD_PLATFORM_SCOPE]
    )
    _call("refreshing the Google access token", credentials.refresh, Request())
    return credentials.token


# --------------------------------------------------------------------------- module-level API (SPEC section 8)


def _ops(config: Config | None, dry_run: bool) -> CloudRun:
    return CloudRun(config if config is not None else load_config(), dry_run=dry_run)


def get_service(env: str, *, dry_run: bool = False, config: Config | None = None) -> dict[str, Any]:
    return _ops(config, dry_run).get_service(env)


def list_revisions(
    env: str, limit: int = 10, *, dry_run: bool = False, config: Config | None = None
) -> list[dict[str, Any]]:
    return _ops(config, dry_run).list_revisions(env, limit)


def current_traffic(env: str, *, dry_run: bool = False, config: Config | None = None) -> dict[str, Any]:
    return _ops(config, dry_run).current_traffic(env)


def deploy_revision(
    env: str,
    image: str,
    *,
    tag: str | None = None,
    no_traffic: bool = False,
    env_vars: Mapping[str, str] | None = None,
    dry_run: bool = False,
    config: Config | None = None,
) -> dict[str, Any]:
    return _ops(config, dry_run).deploy_revision(
        env, image, tag=tag, no_traffic=no_traffic, env_vars=env_vars
    )


def set_traffic(
    env: str,
    splits: Mapping[str, int],
    tags: Mapping[str, str | None] | None = None,
    *,
    dry_run: bool = False,
    config: Config | None = None,
) -> dict[str, Any]:
    return _ops(config, dry_run).set_traffic(env, splits, tags)


def promote(
    env: str, revision: str, *, dry_run: bool = False, config: Config | None = None
) -> dict[str, Any]:
    return _ops(config, dry_run).promote(env, revision)


def rollback(
    env: str, to_revision: str | None = None, *, dry_run: bool = False, config: Config | None = None
) -> dict[str, Any]:
    return _ops(config, dry_run).rollback(env, to_revision)


def revision_metrics(
    env: str, revision: str, minutes: int, *, dry_run: bool = False, config: Config | None = None
) -> dict[str, Any]:
    return _ops(config, dry_run).revision_metrics(env, revision, minutes)
