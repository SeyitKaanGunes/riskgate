from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from riskgate.auth import JwksCache

ISSUER = "https://gitlab.com"
AUDIENCE = "riskgate"
PROJECT_ID = "123"
KID = "test-key-1"


class FakeClock:
    """A settable clock for stores (datetime) and caches (monotonic seconds)."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 10, 10, 12, 0, tzinfo=UTC)
        self.seconds = 1000.0

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.seconds

    def advance(self, **delta: float) -> None:
        step = timedelta(**delta)
        self.now += step
        self.seconds += step.total_seconds()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(scope="session")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def other_rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def jwks_document(rsa_key: rsa.RSAPrivateKey) -> dict[str, Any]:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(rsa_key.public_key()))
    return {"keys": [{**jwk, "kid": KID, "use": "sig", "alg": "RS256"}]}


class CountingFetcher:
    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.calls: list[str] = []
        self.fail = False

    def __call__(self, url: str) -> dict[str, Any]:
        self.calls.append(url)
        if self.fail:
            raise ValueError("JWKS endpoint unavailable")
        return self.document


@pytest.fixture
def fetcher(jwks_document: dict[str, Any]) -> CountingFetcher:
    return CountingFetcher(jwks_document)


@pytest.fixture
def jwks(fetcher: CountingFetcher, clock: FakeClock) -> JwksCache:
    return JwksCache(f"{ISSUER}/oauth/discovery/keys", fetcher=fetcher, clock=clock.monotonic)


@pytest.fixture
def make_token(rsa_key: rsa.RSAPrivateKey) -> Callable[..., str]:
    def factory(*, key: Any = None, kid: str = KID, algorithm: str = "RS256", **overrides: Any) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "project_path:group/showcase:ref_type:branch:ref:main",
            "iat": now,
            "nbf": now,
            "exp": now + 300,
            "project_id": PROJECT_ID,
            "ref_protected": "false",
            "job_source": "pipeline",
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(
            claims, key if key is not None else rsa_key, algorithm=algorithm, headers={"kid": kid}
        )

    return factory


@pytest.fixture
def make_decision() -> Callable[..., dict[str, Any]]:
    def factory(
        mr_iid: int = 12,
        *,
        score: float = 0.231,
        autonomy: str = "hands-off",
        areas: list[str] | None = None,
        sha: str = "abc123",
        created_at: str = "2026-10-10T12:00:00Z",
        **extra: Any,
    ) -> dict[str, Any]:
        decision = {
            "schema": "riskgate.decision/v1",
            "score": score,
            "hard_score": 0.18,
            "semantic_score": 0.3,
            "autonomy": autonomy,
            "band_autonomy": autonomy,
            "contributions": [
                {"feature": "diff_size", "raw": 120, "value": 0.716, "weight": 1.2, "contribution": 0.859},
                {"feature": "semantic_risk", "raw": 0.3, "value": 0.3, "weight": 2.5, "contribution": 0.75},
                {"feature": "fix_attempts", "raw": 0, "value": 0.0, "weight": 0.6, "contribution": 0.0},
            ],
            "fired_rules": [],
            "top_drivers": ["diff_size", "semantic_risk"],
            "missing_inputs": [],
            "areas": areas if areas is not None else ["src/riskgate/ledger"],
            "findings_summary": {"critical": 0, "high": 0, "medium": 1, "low": 0, "secrets": 0},
            "supply_chain": {"new_components": [], "license_violations": []},
            "rollout": {
                "canary_percent": 40,
                "bake_minutes": 6,
                "max_error_ratio": 0.04,
                "max_p95_ms": 1200,
                "min_requests": 30,
                "synthetic_rps": 2,
                "promotion": "auto",
            },
            "policy": {"version": 1, "sha256": "f" * 64},
            "context": {
                "project_id": PROJECT_ID,
                "mr_iid": mr_iid,
                "issue_iid": 7,
                "sha": sha,
                "pipeline_id": "999",
                "pipeline_url": "https://gitlab.com/group/showcase/-/pipelines/999",
                "mr_url": f"https://gitlab.com/group/showcase/-/merge_requests/{mr_iid}",
                "issue_url": "https://gitlab.com/group/showcase/-/issues/7",
                "created_at": created_at,
            },
        }
        decision.update(extra)
        return decision

    return factory
