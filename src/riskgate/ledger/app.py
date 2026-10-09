"""Autonomy Ledger web app: decision API, trust/stats/calibration API and the HTML dashboard."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from riskgate.auth import SCOPE_WRITE, JwksCache, Principal, bearer_token, default_jwks, verify_bearer
from riskgate.ledger import analytics, views
from riskgate.ledger.demo import demo_store
from riskgate.ledger.faults import FaultInjector, request_id
from riskgate.ledger.flags import CALIBRATION_PANEL, FlagClient
from riskgate.ledger.models import RecordError, validate_outcome_update
from riskgate.ledger.settings import LedgerSettings
from riskgate.ledger.store import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    FirestoreStore,
    MemoryStore,
    SQLiteStore,
    Store,
    make_store,
)

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 512 * 1024
ANALYTICS_LIMIT = 1000  # decisions considered by trust, stats, calibration and the dashboard
ANALYTICS_TTL_SECONDS = 5.0  # bounds store reads under synthetic canary load
CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class RecentRecords:
    """Short-lived cache of the newest decisions for read-heavy analytics endpoints."""

    def __init__(
        self, store: Store, *, ttl: float = ANALYTICS_TTL_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._store = store
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._records: list[dict] | None = None
        self._loaded_at = 0.0

    def get(self) -> list[dict]:
        with self._lock:
            if self._records is None or self._clock() - self._loaded_at >= self._ttl:
                self._records = self._store.list_decisions(limit=ANALYTICS_LIMIT)
                self._loaded_at = self._clock()
            return self._records

    def invalidate(self) -> None:
        with self._lock:
            self._records = None


def get_principal(request: Request) -> Principal:
    """Authenticate the bearer token (GitLab OIDC ID token or static Ledger token)."""
    settings: LedgerSettings = request.app.state.settings
    principal = verify_bearer(
        bearer_token(request.headers.get("authorization")),
        audience=settings.audience,
        allowed_project_ids=settings.allowed_project_ids,
        static_tokens=settings.static_tokens,
        issuer=settings.issuer,
        jwks=request.app.state.jwks,
    )
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="a valid bearer token is required",
            headers={"WWW-Authenticate": 'Bearer realm="riskgate-ledger"'},
        )
    return principal


def require_writer(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
    if not principal.has_scope(SCOPE_WRITE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="this token may not write to the Ledger"
        )
    return principal


Writer = Annotated[Principal, Depends(require_writer)]


def store_kind(store: Store) -> str:
    if isinstance(store, FirestoreStore):
        return f"firestore ({store.collection_name})"
    if isinstance(store, SQLiteStore):
        return "sqlite"
    if isinstance(store, MemoryStore):
        return "memory"
    return type(store).__name__


def create_app(
    store: Store | None = None,
    settings: LedgerSettings | None = None,
    *,
    flags: FlagClient | None = None,
    jwks: JwksCache | None = None,
) -> FastAPI:
    settings = settings or LedgerSettings.from_env()
    store, demo = _resolve_store(store, settings)
    if flags is None and settings.flags_enabled:
        flags = FlagClient(
            settings.gitlab_url,
            str(settings.flags_project_id),
            str(settings.unleash_instance_id),
            app_name=settings.env,
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if flags is not None:
            flags.start()
        try:
            yield
        finally:
            if flags is not None:
                flags.stop()

    app = FastAPI(
        title="RiskGate Autonomy Ledger",
        version=settings.version,
        description="Records every RiskGate decision and its production outcome; serves per-area trust.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.jwks = jwks or default_jwks(settings.issuer)
    recent = RecentRecords(store)
    faults = FaultInjector(settings.fault_rate, settings.fault_seed)
    pages = _Pages(settings, store_kind(store), demo)

    @app.middleware("http")
    async def inject_faults(request: Request, call_next: Callable[[Request], Any]) -> Response:
        if (
            faults.active
            and request.method == "GET"
            and request.url.path.startswith("/api/")
            and faults.should_fail(request_id(request.headers))
        ):
            log.warning("injected fault on %s (RISKGATE_FAULT_RATE=%s)", request.url.path, faults.rate)
            return JSONResponse(
                {"detail": "injected fault (RISKGATE_FAULT_RATE)"},
                status_code=500,
                headers={"X-RiskGate-Fault": "injected"},
            )
        return await call_next(request)

    # ---------- probes ----------

    @app.get("/health", tags=["ops"])
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/version", tags=["ops"])
    def version() -> dict:
        return {"version": settings.version, "env": settings.env, "revision": settings.revision}

    # ---------- decisions API ----------

    @app.get("/api/decisions", tags=["decisions"])
    def list_decisions(limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT) -> list[dict]:
        return store.list_decisions(limit=limit)

    @app.get("/api/decisions/{mr_iid}", tags=["decisions"])
    def get_decision(mr_iid: int) -> dict:
        record = store.get_decision(mr_iid)
        if record is None:
            raise HTTPException(status_code=404, detail=f"no decision recorded for !{mr_iid}")
        return record

    @app.post("/api/decisions", status_code=status.HTTP_201_CREATED, tags=["decisions"])
    async def post_decision(request: Request, principal: Writer) -> dict:
        payload = await _json_body(request)
        try:
            record = await run_in_threadpool(store.put_decision, payload)
        except RecordError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        recent.invalidate()
        log.info(
            "recorded decision for !%s (%s) by %s", record["mr_iid"], record["autonomy"], principal.subject
        )
        return record

    @app.patch("/api/decisions/{mr_iid}", tags=["decisions"])
    async def patch_decision(mr_iid: int, request: Request, principal: Writer) -> dict:
        try:
            update = validate_outcome_update(await _json_body(request))
        except RecordError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        record = await run_in_threadpool(
            store.update_outcome, mr_iid, update.outcome, update.detail, update.links, update.release
        )
        if record is None:
            raise HTTPException(status_code=404, detail=f"no decision recorded for !{mr_iid}")
        recent.invalidate()
        log.info("outcome of !%s is now %s (by %s)", mr_iid, update.outcome, principal.subject)
        return record

    # ---------- analytics API ----------

    @app.get("/api/trust", tags=["analytics"])
    def trust(paths: str | None = None) -> dict:
        wanted = [p for p in (paths or "").split(",") if p.strip()]
        return analytics.area_trust(recent.get(), wanted)

    @app.get("/api/stats", tags=["analytics"])
    def stats() -> dict:
        return analytics.compute_stats(recent.get())

    @app.get("/api/calibration", tags=["analytics"])
    def calibration() -> dict:
        return analytics.calibration(recent.get())

    # ---------- HTML ----------

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def dashboard() -> HTMLResponse:
        records = recent.get()
        stats = analytics.compute_stats(records)
        calib = analytics.calibration(records)
        return pages.render(
            "dashboard.html",
            stats=stats,
            autonomy_rows=views.autonomy_rows(stats),
            outcome_rows=views.outcome_rows(stats),
            calibration=calib,
            cal_chart=views.calibration_chart(calib),
            show_calibration=flags is None or flags.is_enabled(CALIBRATION_PANEL, default=True),
            trust_rows=views.trust_rows(analytics.area_trust(records)),
            recent=views.recent_rows(records),
        )

    @app.get("/decisions/{mr_iid}", response_class=HTMLResponse, include_in_schema=False)
    def decision_page(mr_iid: int) -> HTMLResponse:
        record = store.get_decision(mr_iid)
        if record is None:
            return pages.render(
                "message.html",
                status_code=404,
                heading=f"No decision for !{mr_iid}",
                message="The Ledger has no decision recorded for this merge request yet.",
            )
        return pages.render(
            "decision.html",
            record=record,
            rollout=record.get("rollout") if isinstance(record.get("rollout"), dict) else None,
            contributions=views.contribution_rows(record),
            events=views.timeline(record),
            links=views.record_links(record),
        )

    return app


class _Pages:
    """Renders the HTML templates with the shared footer context and security headers."""

    def __init__(self, settings: LedgerSettings, kind: str, demo: bool) -> None:
        self._env = views.make_environment()
        self._base = {
            "settings": settings,
            "store_kind": kind,
            "demo": demo,
            "env_tone": {"production": "tone-critical", "staging": "tone-warning"}.get(settings.env, ""),
        }

    def render(self, template: str, *, status_code: int = 200, **context: Any) -> HTMLResponse:
        html = self._env.get_template(template).render(**self._base, **context)
        return HTMLResponse(
            html,
            status_code=status_code,
            headers={
                "Content-Security-Policy": CSP,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "strict-origin-when-cross-origin",
            },
        )


def _resolve_store(store: Store | None, settings: LedgerSettings) -> tuple[Store, bool]:
    """Pick the store; demo data is only ever loaded into a fresh in-memory store."""
    if store is None and settings.seed_demo and settings.store == "memory":
        log.info("RISKGATE_SEED_DEMO=1: serving sample decisions from memory")
        return demo_store(), True
    if settings.seed_demo:
        log.warning("RISKGATE_SEED_DEMO ignored: demo data is only loaded into a new in-memory store")
    if store is None:
        store = make_store(settings.store, env=settings.env, project=settings.gcp_project)
    return store, False


async def _json_body(request: Request) -> Any:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail=f"body larger than {MAX_BODY_BYTES} bytes")
    try:
        return json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="body is not valid JSON") from None


class _JsonFormatter(logging.Formatter):
    """One JSON object per line, the format Cloud Logging parses into severity and message."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {"severity": record.levelname, "message": record.getMessage(), "logger": record.name}
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def _configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_JsonFormatter())
    logging.basicConfig(
        level=os.environ.get("RISKGATE_LOG_LEVEL", "INFO").upper(), handlers=[handler], force=True
    )


def main() -> None:
    """Console entry point ``riskgate-ledger``: serve on 0.0.0.0:$PORT (the Cloud Run container contract)."""
    _configure_logging()
    uvicorn.run(
        create_app(),
        host="0.0.0.0",  # noqa: S104 - Cloud Run routes traffic to the container on all interfaces
        port=int(os.environ.get("PORT", "8080")),
        proxy_headers=True,
        forwarded_allow_ips="*",
        timeout_graceful_shutdown=8,  # Cloud Run sends SIGKILL 10 s after SIGTERM
        log_config=None,
    )


if __name__ == "__main__":
    main()
