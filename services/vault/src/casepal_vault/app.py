# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Vault HTTP service. Internal only (private network); each caller may use only its endpoints.

Local/CI callers authenticate with per-caller bearer tokens. In Azure (M9) this is replaced by
Entra ID tokens of the callers' managed identities; the endpoint allowlist stays the same.
"""

import base64
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.orm import sessionmaker

from casepal_core.audit import SqlAuditLog
from casepal_core.logging import configure_logging, get_logger
from casepal_core.pii import EntityType, RoleLabel
from casepal_core.service_auth import CallerUnknown, build_callers, database_engine
from casepal_core.settings import Environment
from casepal_core.staff_tokens import build_verifier
from casepal_vault.crypto import AzureKeyVaultKeyProvider, KeyProvider, LocalKeyProvider
from casepal_vault.models import Base, audit_event
from casepal_vault.policy import (
    AccessPolicy,
    AuditSink,
    DenyAllVerifier,
    Principal,
    PrincipalKind,
    SqlAuditSink,
    VerifiedStaffPolicy,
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
    # Staff tokens are verified here too (ADR-0022); same settings as the api.
    staff_auth: str = Field(default="dev", validation_alias="CASEPAL_STAFF_AUTH")
    dev_auth_key: SecretStr = Field(default=SecretStr(""), validation_alias="CASEPAL_DEV_AUTH_KEY")
    entra_tenant_id: str = Field(default="", validation_alias="CASEPAL_ENTRA_TENANT_ID")
    entra_api_audience: str = Field(default="", validation_alias="CASEPAL_ENTRA_API_AUDIENCE")
    entra_require_mfa: bool = Field(default=False, validation_alias="CASEPAL_ENTRA_REQUIRE_MFA")
    # Service callers (ADR-0023): static tokens locally, managed identities in Azure.
    service_auth: str = Field(default="static", validation_alias="CASEPAL_SERVICE_AUTH")
    audience: str = ""  # CASEPAL_VAULT_AUDIENCE, e.g. api://casepal-vault
    callers: str = ""  # CASEPAL_VAULT_CALLERS: "api=<object id>,pseudonymizer=<object id>"
    managed_identity_client_id: str = Field(
        default="", validation_alias="CASEPAL_MANAGED_IDENTITY_CLIENT_ID"
    )
    database_entra_auth: bool = Field(default=False, validation_alias="CASEPAL_DATABASE_ENTRA_AUTH")
    audit_blob_account_url: str = ""  # CASEPAL_VAULT_AUDIT_BLOB_ACCOUNT_URL: WORM mirror (Azure)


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
            "match",  # analysis: drop public sources that name this case (ADR-0021)
            "owner",
            "export_keys",
            "audit_read",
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
    proof: str | None = Field(default=None, max_length=16_384, repr=False)  # staff bearer

    def principal(self) -> Principal:
        return Principal(self.kind, self.subject_id, self.proof)


class OwnerIn(BaseModel):
    principal: PrincipalIn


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


def build_policy(settings: VaultSettings) -> AccessPolicy:
    verifier = build_verifier(
        settings.staff_auth,
        dev_key_hex=settings.dev_auth_key.get_secret_value(),
        tenant_id=settings.entra_tenant_id,
        audiences=[a for a in settings.entra_api_audience.split(",") if a],
        require_mfa=settings.entra_require_mfa,
        deployed=settings.env.is_deployed,
    )
    return VerifiedStaffPolicy(verifier or DenyAllVerifier())


def _audit_mirror(settings: VaultSettings):  # type: ignore[no-untyped-def]
    """Azure: every vault audit row also goes to the immutable ``audit`` container."""
    if not settings.audit_blob_account_url:
        if settings.env.is_deployed:
            raise ValueError("deployed vault requires the audit blob mirror")
        return None
    from casepal_docs.blobstore import AzureBlobStore, audit_mirror

    store = AzureBlobStore(
        account_url=settings.audit_blob_account_url,
        managed_identity_client_id=settings.managed_identity_client_id,
    )
    return audit_mirror(store, prefix="vault")


def build_store(settings: VaultSettings, policy: AccessPolicy | None = None) -> VaultStore:
    engine = database_engine(
        settings.database_url,
        entra=settings.database_entra_auth,
        client_id=settings.managed_identity_client_id,
    )
    if settings.database_url.startswith("sqlite"):
        Base.metadata.create_all(engine)  # tests / ad-hoc; Postgres uses Alembic
    sessions = sessionmaker(engine, expire_on_commit=False)
    audit: AuditSink = SqlAuditSink(
        SqlAuditLog(sessions, audit_event, mirror=_audit_mirror(settings))
    )
    return VaultStore(
        sessions,
        _key_provider(settings),
        bytes.fromhex(settings.blind_master_key.get_secret_value()),
        policy or build_policy(settings),
        audit,
    )


def create_app(store: VaultStore, settings: VaultSettings) -> FastAPI:
    configure_logging()
    app = FastAPI(title="casepal-vault", docs_url=None, redoc_url=None, openapi_url=None)
    resolver = build_callers(
        settings.service_auth,
        static_tokens={
            "pseudonymizer": settings.token_pseudonymizer.get_secret_value(),
            "api": settings.token_api.get_secret_value(),
        },
        tenant_id=settings.entra_tenant_id,
        audience=settings.audience,
        callers=settings.callers,
        deployed=settings.env.is_deployed,
    )

    def caller(authorization: Annotated[str, Header()] = "") -> str:
        try:
            return resolver.caller(authorization.removeprefix("Bearer ").strip())
        except CallerUnknown:
            raise HTTPException(status_code=401) from None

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
        principal = body.principal.principal()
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
        principal = body.principal.principal()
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
        principal = body.principal.principal()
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
        principal = body.principal.principal()
        try:
            return {"text": store.load_draft(case_id, invitation_id, principal)}
        except RevealDenied:
            raise HTTPException(status_code=403) from None

    @app.delete("/v1/cases/{case_id}/drafts/{invitation_id}", dependencies=[allowed("draft")])
    def delete_draft(case_id: str, invitation_id: str) -> dict[str, str]:
        store.delete_draft(case_id, invitation_id)
        return {"status": "deleted"}

    @app.post("/v1/cases/{case_id}/owner", dependencies=[allowed("owner")])
    def bind_owner(case_id: str, body: OwnerIn) -> dict[str, str]:
        try:
            return {"owner": store.bind_owner(case_id, body.principal.principal())}
        except RevealDenied:
            raise HTTPException(status_code=403) from None

    @app.post(
        "/v1/cases/{case_id}/exports/{export_id}/key/wrap", dependencies=[allowed("export_keys")]
    )
    def wrap_export_key(case_id: str, export_id: str, body: DocKeyIn) -> dict[str, str]:
        wrapped = store.wrap_export_key(case_id, export_id, base64.b64decode(body.key_b64))
        return {"wrapped_b64": base64.b64encode(wrapped).decode()}

    @app.post(
        "/v1/cases/{case_id}/exports/{export_id}/key/unwrap", dependencies=[allowed("export_keys")]
    )
    def unwrap_export_key(case_id: str, export_id: str, body: DocKeyOpenIn) -> dict[str, str]:
        try:
            key = store.unwrap_export_key(
                case_id, export_id, base64.b64decode(body.wrapped_b64), body.principal.principal()
            )
        except RevealDenied:
            raise HTTPException(status_code=403) from None
        return {"key_b64": base64.b64encode(key).decode()}

    def _audit_log() -> SqlAuditLog:
        sink = store.audit_sink
        if not isinstance(sink, SqlAuditSink):
            raise HTTPException(status_code=503, detail="audit_not_persistent")
        return sink.log

    @app.get("/v1/audit", dependencies=[allowed("audit_read")])
    def audit_list(
        case_id: str | None = None, after_seq: int = 0, limit: int = 200
    ) -> dict[str, list[dict[str, object]]]:
        return {"events": _audit_log().list(case_id=case_id, after_seq=after_seq, limit=limit)}

    @app.get("/v1/audit/verify", dependencies=[allowed("audit_read")])
    def audit_verify() -> dict[str, object]:
        return _audit_log().verify().as_dict()

    @app.delete("/v1/cases/{case_id}", dependencies=[allowed("shred")])
    def shred(case_id: str) -> dict[str, str]:
        store.shred_case(case_id, actor="api")
        return {"status": "shredded"}

    return app


def app() -> FastAPI:  # uvicorn --factory casepal_vault.app:app
    settings = VaultSettings()
    return create_app(build_store(settings), settings)
