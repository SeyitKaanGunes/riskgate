from __future__ import annotations

import time

import httpx
import pytest
import respx

from riskgate.auth import (
    SCOPE_OPERATOR,
    SCOPE_WRITE,
    JwksCache,
    Principal,
    bearer_token,
    default_jwks,
    fetch_jwks,
    verify_bearer,
)

ISSUER = "https://gitlab.com"
AUDIENCE = "riskgate"
PROJECT_ID = "123"


def verify(token: str | None, jwks: JwksCache, **overrides) -> Principal | None:
    kwargs = {
        "audience": AUDIENCE,
        "allowed_project_ids": {PROJECT_ID},
        "static_tokens": [],
        "issuer": ISSUER,
        "jwks": jwks,
    }
    kwargs.update(overrides)
    return verify_bearer(token, **kwargs)


def test_valid_gitlab_id_token_gets_write_scope(make_token, jwks):
    principal = verify(make_token(), jwks)

    assert principal == Principal(
        kind="gitlab_oidc",
        subject="project_path:group/showcase:ref_type:branch:ref:main",
        project_id=PROJECT_ID,
        ref_protected=False,
        job_source="pipeline",
        scopes=frozenset({SCOPE_WRITE}),
    )


def test_numeric_allowed_project_ids_are_accepted(make_token, jwks):
    assert verify(make_token(), jwks, allowed_project_ids=[123]) is not None


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"aud": "someone-else"}, "wrong audience"),
        ({"project_id": "999"}, "project not allowed"),
        ({"iss": "https://gitlab.example.com"}, "wrong issuer"),
        ({"exp": int(time.time()) - 600, "iat": int(time.time()) - 900}, "expired"),
        ({"sub": None}, "missing subject"),
    ],
)
def test_rejected_claims(make_token, jwks, claims, reason):
    assert verify(make_token(**claims), jwks) is None, reason


def test_token_signed_by_another_key_is_rejected(make_token, jwks, other_rsa_key):
    assert verify(make_token(key=other_rsa_key), jwks) is None


def test_symmetric_algorithm_is_rejected(make_token, jwks):
    token = make_token(key="a-shared-secret-that-is-long-enough-for-hs256", algorithm="HS256")
    assert verify(token, jwks) is None


def test_no_allowed_projects_rejects_every_id_token(make_token, jwks, fetcher):
    assert verify(make_token(), jwks, allowed_project_ids=set()) is None
    assert fetcher.calls == []


@pytest.mark.parametrize(
    ("claims", "operator"),
    [
        ({"ref_protected": "true"}, True),
        ({"job_source": "duo_workflow"}, True),
        ({"ref_protected": "false", "job_source": "web"}, False),
    ],
)
def test_operator_scope(make_token, jwks, claims, operator):
    principal = verify(make_token(**claims), jwks)

    assert principal is not None
    assert principal.has_scope(SCOPE_WRITE)
    assert principal.has_scope(SCOPE_OPERATOR) is operator


def test_static_token_gets_write_scope(jwks):
    principal = verify("s3cret-ledger-token", jwks, static_tokens=["other", "s3cret-ledger-token"])

    assert principal is not None
    assert principal.kind == "static"
    assert principal.scopes == {SCOPE_WRITE}
    assert principal.project_id is None


@pytest.mark.parametrize("token", [None, "", "wrong-token", "a.b.c"])
def test_invalid_tokens_are_rejected(jwks, token):
    assert verify(token, jwks, static_tokens=["s3cret-ledger-token", ""]) is None


@pytest.mark.parametrize(
    ("header", "token"),
    [
        ("Bearer abc", "abc"),
        ("bearer   abc  ", "abc"),
        ("Basic abc", None),
        ("Bearer", None),
        (None, None),
    ],
)
def test_bearer_token_parsing(header, token):
    assert bearer_token(header) == token


def test_jwks_is_cached_for_an_hour(make_token, jwks, fetcher, clock):
    verify(make_token(), jwks)
    verify(make_token(), jwks)
    assert len(fetcher.calls) == 1

    clock.advance(seconds=3599)
    verify(make_token(), jwks)
    assert len(fetcher.calls) == 1

    clock.advance(seconds=2)
    verify(make_token(), jwks)
    assert len(fetcher.calls) == 2
    assert fetcher.calls[0] == f"{ISSUER}/oauth/discovery/keys"


def test_unknown_kid_refreshes_at_most_once_a_minute(make_token, jwks, fetcher, clock):
    assert verify(make_token(), jwks) is not None
    assert verify(make_token(kid="rotated"), jwks) is None
    assert len(fetcher.calls) == 1  # fetched less than a minute ago

    clock.advance(seconds=61)
    assert verify(make_token(kid="rotated"), jwks) is None
    assert len(fetcher.calls) == 2


def test_failed_refresh_keeps_previous_keys(make_token, jwks, fetcher, clock):
    assert verify(make_token(), jwks) is not None
    fetcher.fail = True
    clock.advance(hours=2)

    assert verify(make_token(), jwks) is not None


def test_unreachable_jwks_rejects_token(make_token, jwks, fetcher):
    fetcher.fail = True
    assert verify(make_token(), jwks) is None


@respx.mock
def test_fetch_jwks_over_http(jwks_document):
    route = respx.get("https://gitlab.com/oauth/discovery/keys").mock(
        return_value=httpx.Response(200, json=jwks_document)
    )

    assert fetch_jwks("https://gitlab.com/oauth/discovery/keys") == jwks_document
    assert route.called


@respx.mock
def test_fetch_jwks_rejects_unexpected_body():
    respx.get("https://gitlab.com/oauth/discovery/keys").mock(return_value=httpx.Response(200, json=[]))

    with pytest.raises(ValueError, match="no 'keys'"):
        fetch_jwks("https://gitlab.com/oauth/discovery/keys")


def test_default_jwks_is_shared_per_issuer():
    assert default_jwks("https://gitlab.com/") is default_jwks("https://gitlab.com")
    assert default_jwks("https://gitlab.com").url == "https://gitlab.com/oauth/discovery/keys"
