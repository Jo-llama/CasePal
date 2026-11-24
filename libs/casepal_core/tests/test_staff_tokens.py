from __future__ import annotations

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from casepal_core.staff_tokens import (
    DevTokenVerifier,
    EntraTokenVerifier,
    StaffRole,
    TokenInvalid,
    verify_app,
    verify_user,
)

TENANT = "11111111-2222-3333-4444-555555555555"
AUDIENCE = "api://casepal-test"
OID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


@pytest.fixture(scope="module")
def keys() -> dict[str, Any]:
    return {
        "k1": rsa.generate_private_key(public_exponent=65537, key_size=2048),
        "other": rsa.generate_private_key(public_exponent=65537, key_size=2048),
    }


def _token(private: Any, kid: str = "k1", **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "aud": AUDIENCE,
        "tid": TENANT,
        "oid": OID,
        "sub": "subject-1",
        "scp": "casepal.access",
        "roles": ["HandlingLawyer", "SomethingElse"],
        "amr": ["pwd", "mfa"],
        "iat": now,
        "nbf": now,
        "exp": now + 600,
    }
    claims.update(overrides)
    for key in [k for k, v in overrides.items() if v is None]:
        claims.pop(key)
    return jwt.encode(claims, private, algorithm="RS256", headers={"kid": kid})


def _verifier(keys: dict[str, Any], **kwargs: Any) -> EntraTokenVerifier:
    def lookup(kid: str) -> Any:
        if kid != "k1":
            raise TokenInvalid("unknown_key")
        return keys["k1"].public_key()

    return EntraTokenVerifier(TENANT, [AUDIENCE], keys=lookup, **kwargs)


def test_entra_user_token(keys: dict[str, Any]) -> None:
    verified = verify_user(_verifier(keys, require_mfa=True), _token(keys["k1"]))
    assert verified.oid == OID
    assert verified.roles == frozenset({StaffRole.HANDLING_LAWYER})  # unknown roles dropped
    assert not verified.app_only
    assert verified.tenant_id == TENANT


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"aud": "api://other"}, "invalid_token"),
        ({"iss": "https://login.microsoftonline.com/evil/v2.0"}, "invalid_token"),
        ({"tid": "99999999-0000-0000-0000-000000000000"}, "wrong_tenant"),
        ({"exp": int(time.time()) - 3600}, "invalid_token"),
        ({"oid": None}, "invalid_token"),
        ({"amr": ["pwd"]}, "mfa_required"),
    ],
)
def test_entra_rejections(keys: dict[str, Any], overrides: dict[str, Any], reason: str) -> None:
    with pytest.raises(TokenInvalid) as raised:
        _verifier(keys, require_mfa=True).verify(_token(keys["k1"], **overrides))
    assert raised.value.reason == reason


def test_entra_wrong_key_and_algorithm(keys: dict[str, Any]) -> None:
    verifier = _verifier(keys)
    with pytest.raises(TokenInvalid):
        verifier.verify(_token(keys["other"]))  # signed with another key, same kid
    with pytest.raises(TokenInvalid):
        verifier.verify(_token(keys["k1"], kid="unknown"))
    hs = jwt.encode({"oid": OID}, "x" * 32, algorithm="HS256", headers={"kid": "k1"})
    with pytest.raises(TokenInvalid) as raised:
        verifier.verify(hs)  # no algorithm confusion
    assert raised.value.reason == "invalid_header"


def test_v1_issuer_accepted(keys: dict[str, Any]) -> None:
    token = _token(keys["k1"], iss=f"https://sts.windows.net/{TENANT}/")
    assert _verifier(keys).verify(token).oid == OID


def test_app_only_tokens_are_kept_apart(keys: dict[str, Any]) -> None:
    app = _token(keys["k1"], scp=None, idtyp="app", roles=["Export.Read"], amr=None)
    verifier = _verifier(keys, require_mfa=True)  # MFA does not apply to app tokens
    verified = verify_app(verifier, app)
    assert verified.roles == frozenset({StaffRole.EXPORT_READ})
    with pytest.raises(TokenInvalid):
        verify_user(verifier, app)
    with pytest.raises(TokenInvalid):
        verify_app(verifier, _token(keys["k1"]))


def test_dev_tokens() -> None:
    dev = DevTokenVerifier(b"z" * 32)
    user = dev.verify(dev.issue("lawyer-1", [StaffRole.HANDLING_LAWYER]))
    assert user.oid == "lawyer-1"
    assert not user.app_only
    app = dev.verify(dev.issue("dms", [StaffRole.EXPORT_READ], app=True))
    assert app.app_only
    with pytest.raises(TokenInvalid):
        DevTokenVerifier(b"o" * 32).verify(dev.issue("lawyer-1", []))
    with pytest.raises(TokenInvalid):
        dev.verify(dev.issue("lawyer-1", [], ttl_seconds=-10))
    assert "zzzz" not in repr(dev)
