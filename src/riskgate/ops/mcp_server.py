"""riskgate-ops: an MCP server (Streamable HTTP, stateless, JSON responses) over Cloud Run, the Ledger and the policy.

Callers authenticate with ``Authorization: Bearer <token>``:

* a GitLab OIDC ID token (``aud`` = ``RISKGATE_OIDC_AUDIENCE``, project in ``RISKGATE_ALLOWED_PROJECT_IDS``),
  checked by :func:`riskgate.auth.verify_bearer`. Every valid token may read; tokens from protected refs or
  Duo workflow jobs also get the ``operator`` scope;
* a static key from ``RISKGATE_OPS_KEYS`` (``name:scope:secret``, scope ``reader`` or ``operator``), for humans
  in the IDE or the Duo CLI.

``rollback`` is the only tool that changes anything. It needs the ``operator`` scope and works on production
only: staging and the ops service are redeployed by CI. ``GET /health`` is unauthenticated.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Protocol, TypeVar
from urllib.parse import urlsplit

import anyio.to_thread
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from riskgate import __version__
from riskgate.config import DEFAULT_CONFIG_PATH, Config, ConfigError, load_config
from riskgate.ops.canary import judge
from riskgate.ops.gcp import CloudRun, GcpError, check_name, serving_revisions
from riskgate.policy import AUTONOMY_ORDER, DEFAULT_POLICY_PATH, Policy, PolicyError, load_policy

log = logging.getLogger(__name__)

SERVER_NAME = "riskgate-ops"
DEFAULT_OIDC_ISSUER = "https://gitlab.com"
DEFAULT_PORT = 8080
SCOPE_READER = "reader"
SCOPE_OPERATOR = "operator"
KEY_SCOPES: dict[str, tuple[str, ...]] = {
    SCOPE_READER: (SCOPE_READER,),
    SCOPE_OPERATOR: (SCOPE_READER, SCOPE_OPERATOR),
}
MIN_KEY_LENGTH = 32
ROLLBACK_ENVIRONMENTS = frozenset({"production"})
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")
METRICS_LAG_NOTE = "Cloud Run metrics are sampled every 60 s and visible up to 120 s later."
INSTRUCTIONS = (
    "Read-only views of RiskGate's Cloud Run services (health per revision, revisions, traffic), "
    "Autonomy Ledger decisions and per-area trust, and the active RiskGate policy. "
    "rollback sends all production traffic to a known-good revision and needs the operator scope."
)

Environment = Literal["staging", "production", "ops"]
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)
MUTATING = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)

_PORT_RE = re.compile(r":(\d+|\*)$")
T = TypeVar("T")


class OpsConfigError(ValueError):
    """The riskgate-ops server settings are invalid."""


class OpsBackend(Protocol):
    """The Cloud Run operations the tools use (implemented by :class:`riskgate.ops.gcp.CloudRun`)."""

    def current_traffic(self, env: str) -> dict[str, Any]: ...

    def list_revisions(self, env: str, limit: int = 10) -> list[dict[str, Any]]: ...

    def revision_metrics(self, env: str, revision: str, minutes: int) -> dict[str, Any]: ...

    def rollback(self, env: str, to_revision: str | None = None) -> dict[str, Any]: ...


class LedgerBackend(Protocol):
    """The Ledger reads the tools use (implemented by ``riskgate.ledger_client.LedgerClient``)."""

    def get_decision(self, mr_iid: int) -> dict[str, Any] | None: ...

    def area_trust(self, paths: list[str]) -> dict[str, Any] | None: ...


# --------------------------------------------------------------------------- settings


@dataclass(frozen=True)
class OpsKey:
    name: str
    scope: str
    secret: str = field(repr=False)

    @property
    def scopes(self) -> tuple[str, ...]:
        return KEY_SCOPES[self.scope]


def parse_ops_keys(value: str | None) -> tuple[OpsKey, ...]:
    """Parse ``RISKGATE_OPS_KEYS``: comma-separated ``name:scope:secret`` entries. Errors never echo secrets."""
    keys: list[OpsKey] = []
    entries = [entry.strip() for entry in (value or "").split(",")]
    for index, entry in enumerate((entry for entry in entries if entry), start=1):
        name, _, rest = entry.partition(":")
        scope, _, secret = rest.partition(":")
        where = f"RISKGATE_OPS_KEYS entry {index}"
        if not name or not secret:
            raise OpsConfigError(f"{where} must look like name:scope:secret")
        if scope not in KEY_SCOPES:
            raise OpsConfigError(f"{where} ({name}): scope must be reader or operator, got {scope!r}")
        if len(secret) < MIN_KEY_LENGTH:
            raise OpsConfigError(f"{where} ({name}): the secret must be at least {MIN_KEY_LENGTH} characters")
        keys.append(OpsKey(name=name, scope=scope, secret=secret))
    return tuple(keys)


def match_ops_key(token: str, keys: Iterable[OpsKey]) -> OpsKey | None:
    """The static key whose secret equals ``token`` (constant-time comparison)."""
    for key in keys:
        if hmac.compare_digest(token.encode(), key.secret.encode()):
            return key
    return None


def _host(value: str) -> str:
    value = value.strip()
    if "://" in value:
        value = urlsplit(value).netloc
    return value.strip("/").lower()


def allowed_hosts(configured: Iterable[str], public_url: str = "") -> tuple[str, ...]:
    """``Host`` header values the MCP endpoint accepts: the configured hosts, the public URL's host, and localhost.

    A host given without a port is accepted both bare (what Cloud Run sends) and with any port.
    """
    hosts: list[str] = []
    for raw in (*configured, public_url, *LOCAL_HOSTS):
        host = _host(raw)
        if not host:
            continue
        for variant in (host,) if _PORT_RE.search(host) else (host, f"{host}:*"):
            if variant not in hosts:
                hosts.append(variant)
    return tuple(hosts)


def _csv(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def _base_url(url: str) -> str:
    """Normalize a server URL to its base (no trailing slash, no ``/mcp``)."""
    url = url.strip().rstrip("/")
    return url.removesuffix("/mcp")


@dataclass(frozen=True)
class OpsSettings:
    audience: str = "riskgate"
    issuer: str = DEFAULT_OIDC_ISSUER
    allowed_project_ids: frozenset[str] = frozenset()
    ops_keys: tuple[OpsKey, ...] = ()
    allowed_hosts: tuple[str, ...] = field(default_factory=lambda: allowed_hosts(()))
    public_url: str = ""
    dry_run: bool = False
    config_path: str = DEFAULT_CONFIG_PATH
    policy_path: str = DEFAULT_POLICY_PATH
    port: int = DEFAULT_PORT

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        config_path: str = DEFAULT_CONFIG_PATH,
        policy_path: str = DEFAULT_POLICY_PATH,
        dry_run: bool = False,
    ) -> OpsSettings:
        """Read the runtime settings. The public URL is ``urls.ops`` from the config (``RISKGATE_OPS_URL`` wins)."""
        env = os.environ if environ is None else environ
        public_url = _base_url(load_config(config_path, env).urls.ops)
        try:
            port = int(env.get("PORT") or DEFAULT_PORT)
        except ValueError:
            raise OpsConfigError(f"PORT must be an integer, got {env.get('PORT')!r}") from None
        return cls(
            audience=env.get("RISKGATE_OIDC_AUDIENCE") or "riskgate",
            issuer=env.get("RISKGATE_OIDC_ISSUER") or DEFAULT_OIDC_ISSUER,
            allowed_project_ids=frozenset(_csv(env.get("RISKGATE_ALLOWED_PROJECT_IDS"))),
            ops_keys=parse_ops_keys(env.get("RISKGATE_OPS_KEYS")),
            allowed_hosts=allowed_hosts(_csv(env.get("RISKGATE_MCP_ALLOWED_HOSTS")), public_url),
            public_url=public_url,
            dry_run=dry_run or env.get("RISKGATE_DRY_RUN") == "1",
            config_path=config_path,
            policy_path=policy_path,
            port=port,
        )


# --------------------------------------------------------------------------- authentication


class OpsTokenVerifier(TokenVerifier):
    """Accept RISKGATE_OPS_KEYS static keys and GitLab OIDC ID tokens; map them to reader/operator scopes."""

    def __init__(self, settings: OpsSettings) -> None:
        self._settings = settings

    async def verify_token(self, token: str) -> AccessToken | None:
        key = match_ops_key(token, self._settings.ops_keys)
        if key is not None:
            return AccessToken(token=token, client_id=f"key:{key.name}", scopes=list(key.scopes))
        # verify_bearer may fetch the GitLab JWKS over HTTP: keep it off the event loop.
        return await anyio.to_thread.run_sync(self._verify_gitlab_token, token)

    def _verify_gitlab_token(self, token: str) -> AccessToken | None:
        from riskgate import auth

        principal = auth.verify_bearer(
            token,
            audience=self._settings.audience,
            allowed_project_ids=self._settings.allowed_project_ids,
            static_tokens=(),
            issuer=self._settings.issuer,
        )
        if principal is None:
            return None
        scopes = [SCOPE_READER]
        if SCOPE_OPERATOR in principal.scopes:
            scopes.append(SCOPE_OPERATOR)
        return AccessToken(
            token=token,
            client_id=f"gitlab-ci:{principal.subject}",
            scopes=scopes,
            subject=principal.subject,
            claims={
                "project_id": principal.project_id,
                "ref_protected": principal.ref_protected,
                "job_source": principal.job_source,
            },
        )


def _auth_settings(settings: OpsSettings) -> AuthSettings:
    # The issuer is deliberately our own origin, which serves no OAuth metadata: an MCP client that gets a 401
    # fails fast instead of starting an OAuth flow against GitLab.
    public = urlsplit(settings.public_url) if settings.public_url else None
    issuer = f"{public.scheme}://{public.netloc}" if public else "http://localhost"
    return AuthSettings(
        issuer_url=issuer,
        resource_server_url=f"{settings.public_url}/mcp" if settings.public_url else None,
        required_scopes=[SCOPE_READER],
        validate_token_resource=False,  # verify_bearer checks the audience itself
    )


def _require(scope: str) -> AccessToken:
    token = get_access_token()
    if token is None or scope not in token.scopes:
        raise ToolError(f"This tool needs the {scope} scope.")
    return token


# --------------------------------------------------------------------------- tool logic


class _Backends:
    """Lazily created backends, so the server starts without a Ledger client or Google credentials."""

    def __init__(
        self,
        settings: OpsSettings,
        gcp: OpsBackend | None,
        ledger: LedgerBackend | None,
        policy: Policy | None,
    ) -> None:
        self._settings = settings
        self._gcp = gcp
        self._ledger = ledger
        self._policy = policy
        self._lock = threading.Lock()

    def _config(self) -> Config:
        return load_config(self._settings.config_path)

    def gcp(self) -> OpsBackend:
        with self._lock:
            if self._gcp is None:
                self._gcp = CloudRun(self._config(), dry_run=self._settings.dry_run)
            return self._gcp

    def ledger(self) -> LedgerBackend:
        with self._lock:
            if self._ledger is None:
                from riskgate.ledger_client import LedgerClient

                client = LedgerClient.from_env(self._config())
                if not client.enabled:
                    raise ToolError("The Autonomy Ledger URL is not configured (RISKGATE_LEDGER_URL).")
                self._ledger = client
            return self._ledger

    def policy(self) -> Policy:
        with self._lock:
            if self._policy is None:
                self._policy = load_policy(self._settings.policy_path)
            return self._policy


def health_thresholds(policy: Policy) -> dict[str, Any]:
    """SLO thresholds for a health check: the policy's most lenient error budget, its p95 and sample floor."""
    return {
        "max_error_ratio": policy.rollout.max_error_ratio.low_risk,
        "max_p95_ms": policy.rollout.max_p95_ms,
        "min_requests": policy.rollout.min_requests,
    }


def _overall_status(statuses: list[str]) -> str:
    if "degraded" in statuses:
        return "degraded"
    if "healthy" in statuses:
        return "healthy"
    return "inconclusive"


def service_health(
    gcp: OpsBackend, env: str, minutes: int, revision: str | None, thresholds: Mapping[str, Any]
) -> dict[str, Any]:
    """Metrics and a verdict for one revision, or for every revision that serves traffic."""
    traffic = gcp.current_traffic(env)
    revisions = [check_name(revision)] if revision else serving_revisions(traffic["traffic"])
    rows = []
    for name in revisions:
        metrics = gcp.revision_metrics(env, name, minutes)
        verdict = judge(None, metrics, thresholds)
        rows.append({"revision": name, **metrics, "status": verdict.status, "reasons": verdict.reasons})
    return {
        "environment": env,
        "service": traffic["service"],
        "window_minutes": minutes,
        "status": _overall_status([row["status"] for row in rows]),
        "revisions": rows,
        "traffic": traffic["traffic"],
        "stable_revision": traffic.get("stable_revision"),
        "thresholds": dict(thresholds),
        "note": METRICS_LAG_NOTE,
    }


def explain(policy: Policy) -> dict[str, Any]:
    """The parts of the policy that decide autonomy: thresholds, weights, hard rules and rollout scaling."""
    raw = policy.raw
    return {
        "version": policy.version,
        "sha256": policy.sha256,
        "autonomy_levels": list(AUTONOMY_ORDER),
        "thresholds": raw["thresholds"],
        "bias": raw["bias"],
        "weights": raw["weights"],
        "severity_weights": raw["severity_weights"],
        "disagreement": raw["disagreement"],
        "hard_rules": raw["hard_rules"],
        "rollout": raw["rollout"],
    }


async def _blocking(fn: Callable[[], T]) -> T:
    """Run a blocking backend call on a worker thread; expected failures reach the model as tool errors."""
    try:
        return await anyio.to_thread.run_sync(fn)
    except (GcpError, PolicyError, ConfigError) as exc:
        raise ToolError(str(exc)) from exc


def _audit(event: Mapping[str, Any]) -> None:
    log.warning("riskgate-ops audit %s", json.dumps(dict(event), sort_keys=True, default=str))


def _register_tools(server: MCPServer, backends: _Backends) -> None:
    @server.tool(annotations=READ_ONLY)
    async def get_service_health(
        environment: Environment,
        minutes: Annotated[int, Field(ge=1, le=180, description="Look-back window in minutes")] = 10,
        revision: Annotated[
            str | None, Field(description="One revision; default: every serving revision")
        ] = None,
    ) -> dict[str, Any]:
        """Requests, 5xx error ratio and p95 latency per Cloud Run revision from Cloud Monitoring, each judged
        against the policy SLO, plus the current traffic split."""
        _require(SCOPE_READER)

        def run() -> dict[str, Any]:
            thresholds = health_thresholds(backends.policy())
            return service_health(backends.gcp(), environment, minutes, revision, thresholds)

        return await _blocking(run)

    @server.tool(annotations=READ_ONLY)
    async def list_revisions(environment: Environment) -> list[dict[str, Any]]:
        """The newest Cloud Run revisions of the environment's service with readiness, image, traffic percent and
        tags."""
        _require(SCOPE_READER)
        return await _blocking(lambda: backends.gcp().list_revisions(environment, 10))

    @server.tool(annotations=READ_ONLY)
    async def get_traffic(environment: Environment) -> dict[str, Any]:
        """The current traffic split of the environment's Cloud Run service and its stable revision."""
        _require(SCOPE_READER)
        return await _blocking(lambda: backends.gcp().current_traffic(environment))

    @server.tool(annotations=MUTATING)
    async def rollback(
        environment: Environment,
        to_revision: Annotated[
            str | None, Field(description="Revision to restore; default: the stable revision")
        ] = None,
        reason: Annotated[str, Field(max_length=500, description="Why the rollback is needed")] = "",
    ) -> dict[str, Any]:
        """Send 100% of production traffic to a known-good revision and remove the canary tag. Requires the
        operator scope; production only."""
        token = _require(SCOPE_OPERATOR)
        if environment not in ROLLBACK_ENVIRONMENTS:
            raise ToolError("rollback is limited to production; staging and ops are redeployed by CI.")
        result = await _blocking(lambda: backends.gcp().rollback(environment, to_revision))
        _audit(
            {
                "event": "rollback",
                "by": token.client_id,
                "environment": environment,
                "to_revision": result.get("to_revision"),
                "reason": reason,
                "dry_run": bool(result.get("dry_run")),
            }
        )
        return result | {"by": token.client_id, "reason": reason}

    @server.tool(annotations=READ_ONLY)
    async def get_decision(
        mr_iid: Annotated[int, Field(ge=1, description="Merge request IID")],
    ) -> dict[str, Any]:
        """The RiskGate decision recorded in the Autonomy Ledger for a merge request: score, autonomy, drivers,
        fired rules, rollout plan and outcome."""
        _require(SCOPE_READER)
        decision = await _blocking(lambda: backends.ledger().get_decision(mr_iid))
        if decision is None:
            raise ToolError(
                f"No decision for !{mr_iid} in the Autonomy Ledger (or the Ledger is unreachable)."
            )
        return decision

    @server.tool(annotations=READ_ONLY)
    async def get_area_trust(
        paths: Annotated[list[str], Field(min_length=1, max_length=500, description="Repository file paths")],
    ) -> dict[str, Any]:
        """Per-area rollout history from the Autonomy Ledger (successes, failures and the posterior failure
        rate) for the code areas of the given paths."""
        _require(SCOPE_READER)
        trust = await _blocking(lambda: backends.ledger().area_trust(list(paths)))
        if trust is None:
            raise ToolError("The Autonomy Ledger did not return area trust (it may be unreachable).")
        return trust

    @server.tool(annotations=READ_ONLY)
    async def explain_policy() -> dict[str, Any]:
        """The active RiskGate policy: autonomy thresholds, feature weights, hard rules, rollout scaling and the
        policy file's sha256."""
        _require(SCOPE_READER)
        return await _blocking(lambda: explain(backends.policy()))


async def _health(_request: Request) -> Response:
    return JSONResponse({"status": "ok", "service": SERVER_NAME, "version": __version__})


def build_server(
    settings: OpsSettings,
    *,
    gcp: OpsBackend | None = None,
    ledger: LedgerBackend | None = None,
    policy: Policy | None = None,
) -> tuple[MCPServer, Starlette]:
    """Build the MCP server and its ASGI app (``/mcp`` plus ``/health``). Backends default to the real ones."""
    if not settings.ops_keys and not settings.allowed_project_ids:
        log.warning(
            "riskgate-ops accepts no credentials: set RISKGATE_OPS_KEYS or RISKGATE_ALLOWED_PROJECT_IDS"
        )
    server = MCPServer(
        SERVER_NAME,
        version=__version__,
        instructions=INSTRUCTIONS,
        token_verifier=OpsTokenVerifier(settings),
        auth=_auth_settings(settings),
    )
    _register_tools(server, _Backends(settings, gcp, ledger, policy))
    server.custom_route("/health", methods=["GET"])(_health)
    origins = [f"{scheme}://{host}" for host in settings.allowed_hosts for scheme in ("https", "http")]
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=list(settings.allowed_hosts), allowed_origins=origins
        ),
    )
    return server, app


def serve(settings: OpsSettings) -> None:
    """Serve the MCP app with uvicorn on ``0.0.0.0:<port>`` (Cloud Run needs all interfaces)."""
    import uvicorn

    _server, app = build_server(settings)
    log.info(
        "riskgate-ops %s listening on port %d (dry_run=%s)", __version__, settings.port, settings.dry_run
    )
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_level="info",
    )
