# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Vault HTTP service. Internal only (private network); each caller may use only its endpoints.

Local/CI callers authenticate with per-caller bearer tokens. In Azure (M9) this is replaced by
Entra ID tokens of the callers' managed identities; the endpoint allowlist stays the same.
"""

import base64
import hmac
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from casepal_core.logging import configure_logging, get_logger
from casepal_core.pii import EntityType, RoleLabel
from casepal_core.settings import Environment
from casepal_vault.crypto import AzureKeyVaultKeyProvider, KeyProvider, LocalKeyProvider
from casepal_vault.models import Base
from casepal_vault.policy import (
    AccessPolicy,
    LogAuditSink,
    Principal,
    PrincipalKind,
    TrustedCallerPolicy,
)
from casepal_vault.store import RevealDenied, VaultStore

_log = get_logger("vault_api")


class VaultSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CASEPAL_VAULT_", env_file=".env", extra="ignore")

    env: Environment = Field(default=Environment.LOCAL, validation_alias="CASEPAL_ENV")
    database_url: str = "sqlite+pysqlite:///:memory:"
    local_kek: SecretStr = SecretStr("")  # hex, 32 bytes; local/ci only
    keyvault_key_id: str = ""  # deployed: Key Vault key URL
    blind_master_key: SecretStr = SecretStr("")  # hex, ≥ 32 bytes
    token_pseudonymizer: SecretStr = SecretStr("")
    token_api: SecretStr = SecretStr("")


PERMISSIONS: dict[str, frozenset[str]] = {
    "pseudonymizer": frozenset({"match", "resolve"}),
    "api": frozenset(
        {
            "register",
            "reveal",
            "reveal_contact",
            "raw_store",
            "raw_read",
            "draft",
            "tokens",
            "shred",
            "document_keys",
        }
    ),
}


class RegisterIn(BaseModel):
    entity_type: EntityType
    value: str = Field(min_length=1, max_length=2000)
    role: RoleLabel | None = None
    aliases: list[str] = Field(default_factory=list, max_length=20)


class ResolveIn(BaseModel):
    entity_type: EntityType
    surface: str = Field(min_length=1, max_length=2000)


class TextIn(BaseModel):
    text: str = Field(max_length=200_000)


class PrincipalIn(BaseModel):
    kind: PrincipalKind
    subject_id: str = Field(min_length=1, max_length=128)


class RevealIn(BaseModel):
    tokens: list[str] = Field(max_length=500)
    principal: PrincipalIn


class RawStoreIn(BaseModel):
    message_id: str = Field(min_length=1, max_length=64)
    text: str = Field(max_length=200_000)


class ContactIn(BaseModel):
    token: str = Field(max_length=48)
    purpose: str = Field(pattern=r"^[a-z0-9_:-]{1,64}$")


class DraftIn(BaseModel):
    text: str = Field(max_length=200_000)


class DocKeyIn(BaseModel):
    key_b64: str = Field(max_length=64)


class DocKeyOpenIn(BaseModel):
    wrapped_b64: str = Field(max_length=256)
    principal: PrincipalIn


class DraftReadIn(BaseModel):
    principal: PrincipalIn


class RawReadIn(BaseModel):
    message_id: str
    principal: PrincipalIn


def _key_provider(settings: VaultSettings) -> KeyProvider:
    if settings.keyvault_key_id:
        return AzureKeyVaultKeyProvider(settings.keyvault_key_id)
    if settings.env.is_deployed:
        raise ValueError("deployed vault requires a Key Vault key")
    return LocalKeyProvider(bytes.fromhex(settings.local_kek.get_secret_value()))


def build_store(settings: VaultSettings, policy: AccessPolicy | None = None) -> VaultStore:
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    if settings.database_url.startswith("sqlite"):
        Base.metadata.create_all(engine)  # tests / ad-hoc; Postgres uses Alembic
    return VaultStore(
        sessionmaker(engine, expire_on_commit=False),
        _key_provider(settings),
        bytes.fromhex(settings.blind_master_key.get_secret_value()),
        policy or TrustedCallerPolicy(),  # M8: verified Entra token + case assignments
        LogAuditSink(),
    )


def create_app(store: VaultStore, settings: VaultSettings) -> FastAPI:
    configure_logging()
    app = FastAPI(title="casepal-vault", docs_url=None, redoc_url=None, openapi_url=None)
    callers = {
        name: secret.get_secret_value()
        for name, secret in (
            ("pseudonymizer", settings.token_pseudonymizer),
            ("api", settings.token_api),
        )
        if secret.get_secret_value()
    }

    def caller(authorization: Annotated[str, Header()] = "") -> str:
        presented = authorization.removeprefix("Bearer ").strip()
        for name, token in callers.items():
            if presented and hmac.compare_digest(presented, token):
                return name
        raise HTTPException(status_code=401)

    def allowed(action: str):  # type: ignore[no-untyped-def]
        def check(who: Annotated[str, Depends(caller)]) -> str:
            if action not in PERMISSIONS.get(who, frozenset()):
                _log.warning("vault.forbidden", source=who, reason=action)
                raise HTTPException(status_code=403)
            return who

        return Depends(check)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/cases/{case_id}/match", dependencies=[allowed("match")])
    def match(case_id: str, body: TextIn) -> dict[str, list[dict[str, object]]]:
        hits = store.match(case_id, body.text)
        return {"matches": [{"start": m.start, "end": m.end, "token": m.token} for m in hits]}

    @app.post("/v1/cases/{case_id}/resolve", dependencies=[allowed("resolve")])
    def resolve(case_id: str, body: ResolveIn) -> dict[str, str]:
        return {"token": store.resolve_or_create(case_id, body.entity_type, body.surface)}

    @app.post("/v1/cases/{case_id}/entries", dependencies=[allowed("register")])
    def register(case_id: str, body: RegisterIn) -> dict[str, str]:
        token = store.register(
            case_id, body.entity_type, body.value, body.role, aliases=body.aliases
        )
        return {"token": token}

    @app.get("/v1/cases/{case_id}/tokens", dependencies=[allowed("tokens")])
    def tokens(case_id: str) -> dict[str, list[dict[str, str | None]]]:
        return {
            "tokens": [
                {
                    "token": t.token,
                    "entity_type": t.entity_type,
                    "role_label": t.role_label,
                    "origin": t.origin,
                }
                for t in store.tokens(case_id)
            ]
        }

    @app.post("/v1/cases/{case_id}/reveal", dependencies=[allowed("reveal")])
    def reveal(case_id: str, body: RevealIn) -> dict[str, dict[str, str]]:
        principal = Principal(body.principal.kind, body.principal.subject_id)
        try:
            return {"values": store.reveal(case_id, body.tokens, principal)}
        except RevealDenied:
            raise HTTPException(status_code=403) from None

    @app.post("/v1/cases/{case_id}/raw-messages", dependencies=[allowed("raw_store")])
    def raw_store(case_id: str, body: RawStoreIn) -> dict[str, str]:
        store.store_raw_message(case_id, body.message_id, body.text)
        return {"status": "stored"}

    @app.post("/v1/cases/{case_id}/raw-messages/read", dependencies=[allowed("raw_read")])
    def raw_read(case_id: str, body: RawReadIn) -> dict[str, str | None]:
        principal = Principal(body.principal.kind, body.principal.subject_id)
        try:
            return {"text": store.read_raw_message(case_id, body.message_id, principal)}
        except RevealDenied:
            raise HTTPException(status_code=403) from None

    @app.post("/v1/cases/{case_id}/contacts/reveal", dependencies=[allowed("reveal_contact")])
    def reveal_contact(case_id: str, body: ContactIn) -> dict[str, str]:
        try:
            return {"value": store.reveal_contact(case_id, body.token, purpose=body.purpose)}
        except RevealDenied:
            raise HTTPException(status_code=403) from None

    @app.post(
        "/v1/cases/{case_id}/documents/{document_id}/key/wrap",
        dependencies=[allowed("document_keys")],
    )
    def wrap_doc_key(case_id: str, document_id: str, body: DocKeyIn) -> dict[str, str]:
        wrapped = store.wrap_document_key(case_id, document_id, base64.b64decode(body.key_b64))
        return {"wrapped_b64": base64.b64encode(wrapped).decode()}

    @app.post(
        "/v1/cases/{case_id}/documents/{document_id}/key/unwrap",
        dependencies=[allowed("document_keys")],
    )
    def unwrap_doc_key(case_id: str, document_id: str, body: DocKeyOpenIn) -> dict[str, str]:
        principal = Principal(body.principal.kind, body.principal.subject_id)
        try:
            key = store.unwrap_document_key(
                case_id, document_id, base64.b64decode(body.wrapped_b64), principal
            )
        except RevealDenied:
            raise HTTPException(status_code=403) from None
        return {"key_b64": base64.b64encode(key).decode()}

    @app.put("/v1/cases/{case_id}/drafts/{invitation_id}", dependencies=[allowed("draft")])
    def save_draft(case_id: str, invitation_id: str, body: DraftIn) -> dict[str, str]:
        try:
            store.save_draft(case_id, invitation_id, body.text)
        except RevealDenied:
            raise HTTPException(status_code=403) from None
        return {"status": "saved"}

    @app.post("/v1/cases/{case_id}/drafts/{invitation_id}/read", dependencies=[allowed("draft")])
    def load_draft(case_id: str, invitation_id: str, body: DraftReadIn) -> dict[str, str | None]:
        principal = Principal(body.principal.kind, body.principal.subject_id)
        try:
            return {"text": store.load_draft(case_id, invitation_id, principal)}
        except RevealDenied:
            raise HTTPException(status_code=403) from None

    @app.delete("/v1/cases/{case_id}/drafts/{invitation_id}", dependencies=[allowed("draft")])
    def delete_draft(case_id: str, invitation_id: str) -> dict[str, str]:
        store.delete_draft(case_id, invitation_id)
        return {"status": "deleted"}

    @app.delete("/v1/cases/{case_id}", dependencies=[allowed("shred")])
    def shred(case_id: str) -> dict[str, str]:
        store.shred_case(case_id, actor="api")
        return {"status": "shredded"}

    return app


def app() -> FastAPI:  # uvicorn --factory casepal_vault.app:app
    settings = VaultSettings()
    return create_app(build_store(settings), settings)
