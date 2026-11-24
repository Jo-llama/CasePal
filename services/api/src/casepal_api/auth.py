"""Staff authentication. Entra ID (OIDC) in M8; local/CI use signed dev tokens with the same
claims (oid, roles), so authorisation code is identical in both."""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import jwt


class StaffRole(StrEnum):
    """Entra app roles (brief §5)."""

    HANDLING_LAWYER = "HandlingLawyer"
    ASSISTANT = "Assistant"
    ADMIN = "Admin"


@dataclass(frozen=True, slots=True)
class StaffPrincipal:
    oid: str
    roles: frozenset[StaffRole]


class AuthError(Exception):
    pass


class StaffAuthenticator(Protocol):
    def authenticate(self, bearer: str) -> StaffPrincipal: ...


class DenyAllAuthenticator:
    """Used when no authenticator is configured: every staff request is refused."""

    def authenticate(self, bearer: str) -> StaffPrincipal:
        raise AuthError("not_configured")


_DEV_AUDIENCE = "casepal-dev"
_DEV_ISSUER = "casepal-dev-issuer"


class DevAuthenticator:
    """HS256 tokens for local development and tests only (refused when deployed)."""

    def __init__(self, key: bytes) -> None:
        if len(key) < 32:
            raise ValueError("dev auth key must be at least 32 bytes")
        self._key = key

    def __repr__(self) -> str:
        return "DevAuthenticator(***)"

    def issue(self, oid: str, roles: list[StaffRole], ttl_seconds: int = 3600) -> str:
        now = int(time.time())
        claims = {
            "oid": oid,
            "roles": [r.value for r in roles],
            "aud": _DEV_AUDIENCE,
            "iss": _DEV_ISSUER,
            "iat": now,
            "exp": now + ttl_seconds,
        }
        return jwt.encode(claims, self._key, algorithm="HS256")

    def authenticate(self, bearer: str) -> StaffPrincipal:
        try:
            claims = jwt.decode(
                bearer,
                self._key,
                algorithms=["HS256"],
                audience=_DEV_AUDIENCE,
                issuer=_DEV_ISSUER,
                options={"require": ["exp", "oid", "aud", "iss"]},
            )
        except jwt.PyJWTError:
            raise AuthError("invalid_token") from None
        roles: set[StaffRole] = set()
        for value in claims.get("roles", []):
            try:
                roles.add(StaffRole(value))
            except ValueError:
                continue  # unknown roles are ignored, never mapped
        return StaffPrincipal(oid=str(claims["oid"]), roles=frozenset(roles))
