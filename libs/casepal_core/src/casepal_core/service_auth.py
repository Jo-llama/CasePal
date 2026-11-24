"""Service-to-service authentication (ADR-0023).

Internal services (vault, pseudonymiser) identify their *caller* and then apply a per-caller
endpoint allowlist.

* local/CI: a static bearer token per caller (``StaticCallers``);
* Azure: an Entra app-only token of the caller's managed identity, issued for the callee's app
  registration (audience); the caller is identified by the token's ``oid`` (object id of the
  managed identity) — no shared secrets exist (``EntraCallers``).

Clients use ``TokenSource``: a static string locally, a managed-identity token when deployed.
Also: Entra authentication for Postgres (the managed identity's token is the password).
"""

from __future__ import annotations

import hmac
import threading
import time
from collections.abc import Callable, Generator, Mapping
from typing import Any, Protocol

import httpx

from casepal_core.staff_tokens import TokenInvalid, TokenVerifier


class CallerUnknown(Exception):
    pass


class CallerResolver(Protocol):
    def caller(self, bearer: str) -> str:
        """Name of the calling service (e.g. ``api``) or ``CallerUnknown``."""
        ...


class StaticCallers:
    def __init__(self, tokens: Mapping[str, str]) -> None:
        self._tokens = {name: token for name, token in tokens.items() if token}

    def caller(self, bearer: str) -> str:
        for name, token in self._tokens.items():
            if bearer and hmac.compare_digest(bearer, token):
                return name
        raise CallerUnknown


class EntraCallers:
    """App-only Entra tokens; ``object_ids`` maps managed-identity object ids to caller names."""

    def __init__(self, verifier: TokenVerifier, object_ids: Mapping[str, str]) -> None:
        self._verifier = verifier
        self._names = dict(object_ids)

    def caller(self, bearer: str) -> str:
        try:
            token = self._verifier.verify(bearer)
        except TokenInvalid:
            raise CallerUnknown from None
        if not token.app_only or token.oid not in self._names:
            raise CallerUnknown
        return self._names[token.oid]


def parse_object_ids(raw: str) -> dict[str, str]:
    """``"api=<oid>,pseudonymizer=<oid>"`` → ``{oid: name}``."""
    out: dict[str, str] = {}
    for part in raw.split(","):
        name, _, oid = part.strip().partition("=")
        if name and oid:
            out[oid.strip()] = name.strip()
    return out


# ---- client side -----------------------------------------------------------------------------

TokenSource = Callable[[], str]


def static_token(token: str) -> TokenSource:
    return lambda: token


class ManagedIdentityToken:
    """Token of this container's managed identity for ``scope`` (cached until shortly before
    expiry). ``client_id`` selects a user-assigned identity."""

    def __init__(self, scope: str, client_id: str | None = None) -> None:
        from azure.identity import DefaultAzureCredential, ManagedIdentityCredential

        self._credential: Any = (
            ManagedIdentityCredential(client_id=client_id)
            if client_id
            else DefaultAzureCredential()
        )
        self._scope = scope
        self._token = ""
        self._expires = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            if time.time() > self._expires - 300:
                access = self._credential.get_token(self._scope)
                self._token, self._expires = access.token, float(access.expires_on)
            return self._token


class BearerAuth(httpx.Auth):
    """httpx auth that asks the token source for every request (tokens rotate)."""

    def __init__(self, source: TokenSource) -> None:
        self._source = source

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers["Authorization"] = f"Bearer {self._source()}"
        yield request


def token_source(static: str, *, scope: str = "", client_id: str = "") -> TokenSource:
    """Managed identity when a scope is configured (Azure), else the static token (local)."""
    if scope:
        return ManagedIdentityToken(scope, client_id or None)
    return static_token(static)


# ---- Postgres with Entra ID ------------------------------------------------------------------

POSTGRES_SCOPE = "https://ossrdbms-aad.database.windows.net/.default"


def use_entra_password(engine: Any, source: TokenSource) -> None:
    """Every new connection authenticates with a fresh Entra token as password."""
    from sqlalchemy import event

    @event.listens_for(engine, "do_connect")
    def _token(dialect: Any, conn_rec: Any, cargs: Any, cparams: dict[str, Any]) -> None:
        cparams["password"] = source()


def build_callers(
    mode: str,
    *,
    static_tokens: Mapping[str, str],
    tenant_id: str = "",
    audience: str = "",
    callers: str = "",
    deployed: bool = False,
) -> CallerResolver:
    """``mode``: ``entra`` (managed identities; required when deployed) or ``static``.
    ``audience``: comma-separated — v2 tokens carry the app id, v1 tokens the ``api://`` URI."""
    if mode == "entra":
        from casepal_core.staff_tokens import EntraTokenVerifier

        if not (tenant_id and audience and callers):
            raise ValueError("entra service auth needs tenant, audience and caller object ids")
        audiences = [a.strip() for a in audience.split(",") if a.strip()]
        return EntraCallers(EntraTokenVerifier(tenant_id, audiences), parse_object_ids(callers))
    if deployed:
        raise ValueError("deployed services must authenticate callers with Entra ID")
    return StaticCallers(static_tokens)


def database_engine(url: str, *, entra: bool = False, client_id: str = "", **kwargs: Any) -> Any:
    """SQLAlchemy engine; with ``entra`` the managed identity's token is the password."""
    from sqlalchemy import create_engine

    engine = create_engine(url, pool_pre_ping=True, pool_recycle=1800, **kwargs)
    if entra:
        use_entra_password(engine, ManagedIdentityToken(POSTGRES_SCOPE, client_id or None))
    return engine
