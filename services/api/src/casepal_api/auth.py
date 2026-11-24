"""Staff and integration authentication (brief §5, ADR-0022).

Deployed: Microsoft Entra ID access tokens (``EntraTokenVerifier``). Local/CI: HS256 dev tokens
with the same claims (``oid``, ``roles``, ``scp``/``idtyp``), so authorisation code is identical.
The verified bearer is kept on the principal (never logged) and forwarded to the vault, which
verifies it again before revealing real values.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from casepal_core.staff_tokens import (
    DevTokenVerifier,
    StaffRole,
    TokenInvalid,
    TokenVerifier,
)

__all__ = [
    "AuthError",
    "DenyAllAuthenticator",
    "DevAuthenticator",
    "StaffAuthenticator",
    "StaffPrincipal",
    "StaffRole",
    "TokenAuthenticator",
]


@dataclass(frozen=True, slots=True)
class StaffPrincipal:
    oid: str
    roles: frozenset[StaffRole]
    app_only: bool = False
    token: str = field(default="", repr=False, compare=False)


class AuthError(Exception):
    pass


class StaffAuthenticator(Protocol):
    def authenticate(self, bearer: str) -> StaffPrincipal: ...


class DenyAllAuthenticator:
    """Used when no authenticator is configured: every staff request is refused."""

    def authenticate(self, bearer: str) -> StaffPrincipal:
        raise AuthError("not_configured")


class TokenAuthenticator:
    def __init__(self, verifier: TokenVerifier) -> None:
        self._verifier = verifier

    def authenticate(self, bearer: str) -> StaffPrincipal:
        try:
            verified = self._verifier.verify(bearer)
        except TokenInvalid:
            raise AuthError("invalid_token") from None
        return StaffPrincipal(
            oid=verified.oid, roles=verified.roles, app_only=verified.app_only, token=bearer
        )


class DevAuthenticator(TokenAuthenticator):
    """HS256 tokens for local development and tests only (refused when deployed)."""

    def __init__(self, key: bytes) -> None:
        self._dev = DevTokenVerifier(key)
        super().__init__(self._dev)

    def __repr__(self) -> str:
        return "DevAuthenticator(***)"

    @property
    def verifier(self) -> DevTokenVerifier:
        return self._dev

    def issue(
        self, oid: str, roles: Sequence[StaffRole], ttl_seconds: int = 3600, *, app: bool = False
    ) -> str:
        return self._dev.issue(oid, roles, ttl_seconds, app=app)
