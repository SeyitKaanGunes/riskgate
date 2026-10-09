"""Bearer-token verification shared by the Autonomy Ledger and the riskgate-ops MCP server.

Two kinds of callers are accepted:

* GitLab CI and Duo flow jobs present a GitLab OIDC ID token (RS256 JWT, ``iss=https://gitlab.com``).
  The token is only accepted when its ``project_id`` claim is in the configured allow-list: GitLab.com
  uses one issuer for every tenant, so the project allow-list is what makes the token ours. Its ``aud``
  claim decides what it may do:

  - the primary audience (``riskgate``, ``RISKGATE_OIDC_AUDIENCE``) gets ``write``, and ``operator`` too
    when the job ran on a protected ref (``ref_protected == "true"``). CI jobs use it;
  - the read-only audience (``riskgate-readonly``, ``RISKGATE_OIDC_READONLY_AUDIENCE``) gets ``read``
    only. Duo flow jobs (``.gitlab/duo/agent-config.yml``) and the ``monitor:agent`` CI job use it, so a
    token that leaks out of an agent sandbox can neither write the Ledger nor roll back production.
* Static tokens (``RISKGATE_LEDGER_TOKENS``) as a fallback for local runs and manual operations.
"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any, Literal, TypeAlias

import httpx
import jwt

log = logging.getLogger(__name__)

DEFAULT_ISSUER = "https://gitlab.com"
DEFAULT_AUDIENCE = "riskgate"
DEFAULT_READONLY_AUDIENCE = "riskgate-readonly"
JWKS_PATH = "/oauth/discovery/keys"
JWKS_TTL_SECONDS = 3600.0
# An unknown ``kid`` triggers an early refresh (key rotation), but at most this often.
JWKS_MIN_REFRESH_SECONDS = 60.0
CLOCK_SKEW_SECONDS = 30

SCOPE_READ = "read"
SCOPE_WRITE = "write"
SCOPE_OPERATOR = "operator"

JwksFetcher = Callable[[str], dict[str, Any]]
# One audience name or several.
Audiences: TypeAlias = str | Collection[str]


@dataclass(frozen=True)
class Principal:
    """An authenticated caller. ``audience`` is the ID token audience that was accepted (None for static tokens)."""

    kind: Literal["gitlab_oidc", "static"]
    subject: str
    project_id: str | None
    ref_protected: bool
    job_source: str | None
    scopes: frozenset[str]
    audience: str | None = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def audience_set(value: Audiences | None) -> frozenset[str]:
    """Normalize one audience or several to a set of non-empty names."""
    if value is None:
        return frozenset()
    items = [value] if isinstance(value, str) else list(value)
    return frozenset(item.strip() for item in items if isinstance(item, str) and item.strip())


def fetch_jwks(url: str) -> dict[str, Any]:
    """Download a JWKS document."""
    response = httpx.get(url, timeout=5.0, headers={"Accept": "application/json"})
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
        raise ValueError(f"JWKS at {url} has no 'keys' list")
    return body


class JwksCache:
    """Thread-safe JWKS cache: refreshed after ``ttl`` seconds, or early when an unknown key id shows up."""

    def __init__(
        self,
        url: str,
        *,
        fetcher: JwksFetcher = fetch_jwks,
        ttl: float = JWKS_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.url = url
        self._fetcher = fetcher
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None

    def get_key(self, kid: str) -> jwt.PyJWK | None:
        with self._lock:
            if self._is_stale() or (kid not in self._keys and self._may_refresh_early()):
                self._refresh()
            return self._keys.get(kid)

    def _is_stale(self) -> bool:
        return self._fetched_at is None or self._clock() - self._fetched_at >= self._ttl

    def _may_refresh_early(self) -> bool:
        return self._fetched_at is None or self._clock() - self._fetched_at >= JWKS_MIN_REFRESH_SECONDS

    def _refresh(self) -> None:
        try:
            document = self._fetcher(self.url)
            keys = jwt.PyJWKSet.from_dict(document).keys
        except (httpx.HTTPError, ValueError, jwt.PyJWTError) as exc:
            # Keep serving the previous keys; a failed refresh must not lock everyone out.
            log.warning("JWKS refresh from %s failed: %s", self.url, exc)
            return
        self._keys = {key.key_id: key for key in keys if key.key_id}
        self._fetched_at = self._clock()


_default_caches: dict[str, JwksCache] = {}
_default_caches_lock = threading.Lock()


def default_jwks(issuer: str = DEFAULT_ISSUER) -> JwksCache:
    """The process-wide JWKS cache for an issuer."""
    issuer = issuer.rstrip("/")
    with _default_caches_lock:
        cache = _default_caches.get(issuer)
        if cache is None:
            cache = _default_caches[issuer] = JwksCache(issuer + JWKS_PATH)
        return cache


def bearer_token(authorization: str | None) -> str | None:
    """Extract the token from an ``Authorization: Bearer <token>`` header value."""
    if not authorization:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


@dataclass(frozen=True)
class _Audiences:
    """The audiences an ID token may carry: primary ones grant write, read-only ones grant read."""

    primary: frozenset[str]
    readonly: frozenset[str]

    @property
    def accepted(self) -> list[str]:
        return sorted(self.primary | self.readonly)

    def classify(self, claim: object) -> tuple[str, bool] | None:
        """The accepted audience of a token's ``aud`` claim and whether it is read-only (primary wins)."""
        claimed = [claim] if isinstance(claim, str) else claim if isinstance(claim, list) else []
        names = [name for name in claimed if isinstance(name, str)]
        for pool, read_only in ((self.primary, False), (self.readonly, True)):
            match = next((name for name in names if name in pool), None)
            if match is not None:
                return match, read_only
        return None


def verify_bearer(
    token: str | None,
    *,
    audience: Audiences,
    allowed_project_ids: Collection[str | int],
    static_tokens: Collection[str],
    readonly_audience: Audiences | None = None,
    issuer: str = DEFAULT_ISSUER,
    jwks: JwksCache | None = None,
) -> Principal | None:
    """Return the caller's Principal, or None when the token is not acceptable.

    ``audience`` names the primary audience(s): their ID tokens get ``write``, plus ``operator`` from a
    protected ref. ``readonly_audience`` names audiences whose ID tokens only get ``read``. A token that
    carries a primary audience is a primary token. An audience configured as both is treated as read-only,
    so a misconfiguration fails closed.
    """
    if not token:
        return None
    static = _match_static(token, static_tokens)
    if static is not None:
        return static
    if token.count(".") != 2:
        return None
    readonly = audience_set(readonly_audience)
    return _verify_gitlab_id_token(
        token,
        audiences=_Audiences(primary=audience_set(audience) - readonly, readonly=readonly),
        allowed_project_ids={str(pid).strip() for pid in allowed_project_ids if str(pid).strip()},
        issuer=issuer.rstrip("/"),
        jwks=jwks or default_jwks(issuer),
    )


def _match_static(token: str, static_tokens: Collection[str]) -> Principal | None:
    for index, known in enumerate(t for t in static_tokens if t):
        if hmac.compare_digest(token.encode(), known.encode()):
            return Principal(
                kind="static",
                subject=f"static-token-{index + 1}",
                project_id=None,
                ref_protected=False,
                job_source=None,
                scopes=frozenset({SCOPE_WRITE}),
            )
    return None


def _verify_gitlab_id_token(
    token: str, *, audiences: _Audiences, allowed_project_ids: set[str], issuer: str, jwks: JwksCache
) -> Principal | None:
    if not allowed_project_ids:
        log.warning("rejected GitLab ID token: no allowed project ids are configured")
        return None
    if not audiences.accepted:
        log.warning("rejected GitLab ID token: no audience is configured")
        return None
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as exc:
        log.info("rejected bearer token: malformed JWT header (%s)", exc)
        return None
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str):
        log.info("rejected JWT: unsupported alg %r or missing kid", header.get("alg"))
        return None
    key = jwks.get_key(kid)
    if key is None:
        log.info("rejected JWT: unknown signing key %s", kid)
        return None
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=audiences.accepted,
            issuer=issuer,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            leeway=CLOCK_SKEW_SECONDS,
        )
    except jwt.PyJWTError as exc:
        log.info("rejected JWT: %s", exc)
        return None
    project_id = str(claims.get("project_id", "")).strip()
    if project_id not in allowed_project_ids:
        log.warning("rejected JWT from project %r (not in the allow-list)", project_id or None)
        return None
    matched = audiences.classify(claims.get("aud"))
    if matched is None:  # unreachable after jwt.decode checked the audience; fail closed anyway
        log.info("rejected JWT: no accepted audience in %r", claims.get("aud"))
        return None
    audience, read_only = matched
    return _principal_from_claims(claims, project_id, audience=audience, read_only=read_only)


def token_scopes(*, read_only: bool, ref_protected: bool) -> frozenset[str]:
    """Scopes of a GitLab ID token: ``read`` for the read-only audience; else ``write`` (+ ``operator``)."""
    if read_only:
        return frozenset({SCOPE_READ})
    if ref_protected:
        return frozenset({SCOPE_WRITE, SCOPE_OPERATOR})
    return frozenset({SCOPE_WRITE})


def _principal_from_claims(
    claims: dict[str, Any], project_id: str, *, audience: str, read_only: bool
) -> Principal:
    ref_protected = str(claims.get("ref_protected", "")).lower() == "true"
    job_source = claims.get("job_source")
    job_source = str(job_source) if job_source is not None else None
    return Principal(
        kind="gitlab_oidc",
        subject=str(claims["sub"]),
        project_id=project_id,
        ref_protected=ref_protected,
        job_source=job_source,
        scopes=token_scopes(read_only=read_only, ref_protected=ref_protected),
        audience=audience,
    )
