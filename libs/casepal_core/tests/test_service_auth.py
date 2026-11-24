from __future__ import annotations

import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from casepal_core.service_auth import (
    BearerAuth,
    CallerUnknown,
    EntraCallers,
    StaticCallers,
    parse_object_ids,
)
from casepal_core.staff_tokens import EntraTokenVerifier

TENANT = "11111111-2222-3333-4444-555555555555"
VAULT_AUDIENCE = "api://casepal-vault"
API_MI = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER_MI = "aaaaaaaa-0000-0000-0000-000000000099"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _token(oid: str, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "aud": VAULT_AUDIENCE,
        "tid": TENANT,
        "oid": oid,
        "sub": oid,
        "idtyp": "app",
        "iat": now,
        "exp": now + 600,
    }
    claims.update(overrides)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture
def callers() -> EntraCallers:
    verifier = EntraTokenVerifier(TENANT, [VAULT_AUDIENCE], keys=lambda kid: KEY.public_key())
    return EntraCallers(verifier, parse_object_ids(f"api={API_MI}, pseudonymizer=bbbb"))


def test_managed_identity_tokens_identify_the_caller(callers: EntraCallers) -> None:
    assert callers.caller(_token(API_MI)) == "api"


@pytest.mark.parametrize(
    "token",
    [
        _token(OTHER_MI),  # not on the allowlist
        _token(API_MI, aud="api://casepal-api"),  # issued for another service
        _token(API_MI, idtyp=None, scp="user_impersonation"),  # a user token
        "garbage",
    ],
)
def test_other_tokens_are_refused(callers: EntraCallers, token: str) -> None:
    with pytest.raises(CallerUnknown):
        callers.caller(token)


def test_static_callers() -> None:
    static = StaticCallers({"api": "tok-api", "pseudonymizer": ""})
    assert static.caller("tok-api") == "api"
    with pytest.raises(CallerUnknown):
        static.caller("")  # an unset token never matches an empty bearer


def test_bearer_auth_asks_the_source_per_request() -> None:
    tokens = iter(["t1", "t2"])
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        return httpx.Response(200)

    with httpx.Client(
        transport=httpx.MockTransport(handler), auth=BearerAuth(lambda: next(tokens))
    ) as c:
        c.get("https://vault.internal/healthz")
        c.get("https://vault.internal/healthz")
    assert seen == ["Bearer t1", "Bearer t2"]
