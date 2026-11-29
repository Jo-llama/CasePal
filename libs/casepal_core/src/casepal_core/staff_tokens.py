"""Staff and integration tokens (brief §5, ADR-0022).

Verified in the api *and* in the vault, so a compromised api cannot reveal real values without a
valid token of the case's handling lawyer.

* ``EntraTokenVerifier`` — Microsoft Entra ID access tokens for the CasePal API app registration
  (single tenant; RS256 against the tenant's JWKS; v1 and v2 issuers; app roles in ``roles``).
* ``DevTokenVerifier`` — HS256 tokens with the same claims for local development and CI. Refused
  in deployed environments by the settings of each service.

User tokens (delegated, ``scp`` present) and app-only tokens (``idtyp=app``, the DMS integration)
are kept apart: ``verify_user`` refuses app tokens and ``verify_app`` refuses user tokens.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import jwt


class StaffRole(StrEnum):
    """Entra app roles of the CasePal API registration."""

    HANDLING_LAWYER = "HandlingLawyer"
    ASSISTANT = "Assistant"
    ADMIN = "Admin"
    EXPORT_READ = "Export.Read"  # app role for the DMS integration (app-only tokens)


class TokenInvalid(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class VerifiedToken:
    oid: str
    roles: frozenset[StaffRole]
    app_only: bool
    tenant_id: str | None = None
    raw: str = field(default="", repr=False)  # the bearer itself, forwarded to the vault


class TokenVerifier(Protocol):
    def verify(self, token: str) -> VerifiedToken: ...


def _roles(claims: Mapping[str, Any]) -> frozenset[StaffRole]:
    out: set[StaffRole] = set()
    for value in claims.get("roles") or []:
        try:
            out.add(StaffRole(value))
        except ValueError:
            continue  # unknown roles are ignored, never mapped
    return frozenset(out)


def verify_user(verifier: TokenVerifier, token: str) -> VerifiedToken:
    verified = verifier.verify(token)
    if verified.app_only:
        raise TokenInvalid("app_token_not_allowed")
    return verified


def verify_app(verifier: TokenVerifier, token: str) -> VerifiedToken:
    verified = verifier.verify(token)
    if not verified.app_only:
        raise TokenInvalid("user_token_not_allowed")
    return verified


# ---- development ------------------------------------------------------------------------

DEV_AUDIENCE = "casepal-dev"
DEV_ISSUER = "casepal-dev-issuer"


class DevTokenVerifier:
    def __init__(self, key: bytes) -> None:
        if len(key) < 32:
            raise ValueError("dev auth key must be at least 32 bytes")
        self._key = key

    def __repr__(self) -> str:
        return "DevTokenVerifier(***)"

    def issue(
        self, oid: str, roles: Sequence[StaffRole], ttl_seconds: int = 3600, *, app: bool = False
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "oid": oid,
            "roles": [r.value for r in roles],
            "aud": DEV_AUDIENCE,
            "iss": DEV_ISSUER,
            "iat": now,
            "exp": now + ttl_seconds,
        }
        if app:
            claims["idtyp"] = "app"
        else:
            claims["scp"] = "casepal.access"
        return jwt.encode(claims, self._key, algorithm="HS256")

    def verify(self, token: str) -> VerifiedToken:
        try:
            claims = jwt.decode(
                token,
                self._key,
                algorithms=["HS256"],
                audience=DEV_AUDIENCE,
                issuer=DEV_ISSUER,
                options={"require": ["exp", "oid", "aud", "iss"]},
            )
        except jwt.PyJWTError:
            raise TokenInvalid("invalid_token") from None
        return VerifiedToken(
            oid=str(claims["oid"]),
            roles=_roles(claims),
            app_only=claims.get("idtyp") == "app",
            raw=token,
        )


# ---- Microsoft Entra ID -------------------------------------------------------------------

KeyLookup = Callable[[str], Any]  # kid → public key


class JwksKeys:
    """Signing keys of the tenant (cached by PyJWKClient; refetched for unknown key ids)."""

    def __init__(self, tenant_id: str) -> None:
        self._client = jwt.PyJWKClient(
            f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys",
            cache_keys=True,
            lifespan=3600,
        )

    def __call__(self, kid: str) -> Any:
        for key in self._client.get_signing_keys():
            if key.key_id == kid:
                return key.key
        raise TokenInvalid("unknown_key")


class EntraTokenVerifier:
    def __init__(
        self,
        tenant_id: str,
        audiences: Sequence[str],
        *,
        keys: KeyLookup | None = None,
        require_mfa: bool = False,
        leeway: int = 60,
    ) -> None:
        if not tenant_id or not audiences:
            raise ValueError("tenant id and audience are required")
        self._tenant = tenant_id
        self._audiences = list(audiences)
        self._keys = keys or JwksKeys(tenant_id)
        self._require_mfa = require_mfa
        self._leeway = leeway
        self._issuers = [
            f"https://login.microsoftonline.com/{tenant_id}/v2.0",
            f"https://sts.windows.net/{tenant_id}/",
        ]

    def verify(self, token: str) -> VerifiedToken:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise TokenInvalid("invalid_token") from None
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise TokenInvalid("invalid_header")
        key = self._keys(str(header["kid"]))
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self._audiences,
                issuer=self._issuers,
                leeway=self._leeway,
                options={"require": ["exp", "iat", "aud", "iss", "oid", "tid"]},
            )
        except jwt.PyJWTError:
            raise TokenInvalid("invalid_token") from None
        if claims.get("tid") != self._tenant:
            raise TokenInvalid("wrong_tenant")
        app_only = claims.get("idtyp") == "app" or (
            "scp" not in claims and claims.get("oid") == claims.get("sub")
        )
        if self._require_mfa and not app_only and "mfa" not in (claims.get("amr") or []):
            raise TokenInvalid("mfa_required")
        return VerifiedToken(
            oid=str(claims["oid"]),
            roles=_roles(claims),
            app_only=app_only,
            tenant_id=str(claims["tid"]),
            raw=token,
        )


def build_verifier(
    mode: str,
    *,
    dev_key_hex: str = "",
    tenant_id: str = "",
    audiences: Sequence[str] = (),
    require_mfa: bool = False,
    deployed: bool = False,
) -> TokenVerifier | None:
    """``mode``: ``entra`` or ``dev``. Deployed environments must use Entra (dev is refused).
    Returns None when nothing is configured (callers then refuse every staff token)."""
    if mode == "entra":
        return EntraTokenVerifier(tenant_id, audiences, require_mfa=require_mfa)
    if deployed:
        raise ValueError("deployed environments must use Entra ID staff tokens")
    if mode == "dev" and dev_key_hex:
        return DevTokenVerifier(bytes.fromhex(dev_key_hex))
    return None
