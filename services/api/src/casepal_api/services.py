"""Service container: everything the routes need, built once per app (tests inject fakes)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.agent.agent import IntakeAgent
from casepal_api.agent.locks import CaseLocks, PostgresCaseLocks
from casepal_api.agent.template_prompts import register_all
from casepal_api.analysis.deadlines import RECEIPT_KEY, DeadlineWatch
from casepal_api.analysis.engine import AnalysisEngine
from casepal_api.analysis.wiring import (
    AnalysisRunner,
    ImmediateAnalysis,
    InProcessAnalysis,
    wire_analysis,
)
from casepal_api.audit import AppAudit, blob_mirror
from casepal_api.auth import DenyAllAuthenticator, StaffAuthenticator, TokenAuthenticator
from casepal_api.db import Base, SqlReviewQueue, audit_event
from casepal_api.documents import (
    DocumentService,
    ImmediateRunner,
    InProcessRunner,
    JobRunner,
)
from casepal_api.exports import ExportService
from casepal_api.gate import IntakeGate, PseudonymiserHttpClient, PseudonymiserPort
from casepal_api.links import LinkService
from casepal_api.notify import Notifier, OutboxDevNotifier, SmtpDevNotifier
from casepal_api.retention import RetentionService
from casepal_api.settings import ApiSettings
from casepal_api.templates import TemplateRegistry
from casepal_core.audit import SqlAuditLog
from casepal_core.pii import EntityType, RoleLabel
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_core.service_auth import database_engine, token_source
from casepal_core.settings import LLMProvider
from casepal_core.staff_tokens import build_verifier
from casepal_docs.blobstore import AzureBlobStore, BlobStore, InMemoryBlobStore
from casepal_docs.extract import AzureDocumentIntelligenceOcr, OcrEngine, TesseractOcr
from casepal_docs.processor import DocumentProcessor
from casepal_docs.scanner import (
    ClamAVScanner,
    DefenderQuarantineScanner,
    MalwareScanner,
    StubScanner,
)
from casepal_legal.index.base import SearchIndex
from casepal_llm import LLMClient, build_llm_client
from casepal_vault.policy import Principal


class _HasToken(Protocol):
    @property
    def token(self) -> str: ...


class ApiVault(Protocol):
    def register(
        self,
        case_id: str,
        entity_type: EntityType,
        value: str,
        role: RoleLabel | None = None,
        *,
        aliases: Sequence[str] = (),
    ) -> str: ...

    def reveal_contact(self, case_id: str, token: str, *, purpose: str) -> str: ...

    def save_draft(self, case_id: str, invitation_id: str, text: str) -> None: ...

    def load_draft(self, case_id: str, invitation_id: str, principal: Principal) -> str | None: ...

    def delete_draft(self, case_id: str, invitation_id: str) -> None: ...

    def store_raw_message(self, case_id: str, message_id: str, text: str) -> None: ...

    def read_raw_message(
        self, case_id: str, message_id: str, principal: Principal
    ) -> str | None: ...

    def tokens(self, case_id: str) -> Sequence[_HasToken]: ...

    def reveal(
        self, case_id: str, tokens: Sequence[str], principal: Principal
    ) -> dict[str, str]: ...

    def wrap_document_key(self, case_id: str, document_id: str, key: bytes) -> bytes: ...

    def unwrap_document_key(
        self, case_id: str, document_id: str, wrapped: bytes, principal: Principal
    ) -> bytes: ...

    def match(self, case_id: str, text: str) -> Sequence[object]: ...

    def bind_owner(self, case_id: str, principal: Principal) -> str: ...

    def wrap_export_key(self, case_id: str, export_id: str, key: bytes) -> bytes: ...

    def unwrap_export_key(
        self, case_id: str, export_id: str, wrapped: bytes, principal: Principal
    ) -> bytes: ...

    def shred_case(self, case_id: str, *, actor: str) -> None: ...

    def audit_events(
        self, case_id: str | None = None, after_seq: int = 0, limit: int = 200
    ) -> list[dict[str, object]]: ...

    def audit_verify(self) -> dict[str, object]: ...


@dataclass
class Services:
    settings: ApiSettings
    sessions: sessionmaker[Session]
    vault: ApiVault
    notifier: Notifier
    authenticator: StaffAuthenticator
    links: LinkService
    templates: TemplateRegistry
    prompts: PromptRegistry
    llm: LLMClient
    gate: IntakeGate
    agent: IntakeAgent
    documents: DocumentService
    jobs: JobRunner
    analysis: AnalysisEngine | None = None
    analysis_jobs: AnalysisRunner | None = None
    deadlines: DeadlineWatch | None = None
    audit: AppAudit | None = None
    retention: RetentionService | None = None
    exports: ExportService | None = None


def wire_intake(
    settings: ApiSettings,
    sessions: sessionmaker[Session],
    vault: ApiVault,
    pseudonymiser: PseudonymiserPort,
    templates: TemplateRegistry,
    prompts: PromptRegistry,
    llm: LLMClient,
    *,
    on_fact: Callable[[str, str], object] | None = None,
    locks: CaseLocks | None = None,
) -> tuple[IntakeGate, IntakeAgent]:
    """Shared by production wiring and tests: one prompt registry for templates and the LLM."""
    register_all(prompts, templates)
    gate = IntakeGate(pseudonymiser, vault, SqlReviewQueue(sessions))
    agent = IntakeAgent(
        sessions, gate, llm, prompts, templates, vault, on_fact=on_fact, locks=locks
    )
    return gate, agent


def deadline_hook(watch: DeadlineWatch) -> Callable[[str, str], object]:
    """Raise the lawyer's alert as soon as the date of receipt is recorded (ADR-0012)."""

    def hook(case_id: str, key: str) -> object:
        return watch.check(case_id) if key == RECEIPT_KEY else None

    return hook


def build_services(settings: ApiSettings) -> Services:
    url = settings.app_database_url
    if url.startswith("sqlite"):
        engine = create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)  # ad-hoc local runs; Postgres uses Alembic
    else:
        engine = database_engine(
            url,
            entra=settings.database_entra_auth,
            client_id=settings.managed_identity_client_id,
        )
    sessions = sessionmaker(engine, expire_on_commit=False)

    from casepal_vault.client import VaultApiClient

    vault = VaultApiClient(
        settings.vault_url,
        token_source(
            settings.vault_token.get_secret_value(),
            scope=settings.vault_scope,
            client_id=settings.managed_identity_client_id,
        ),
    )
    notifier = build_notifier(settings)
    verifier = build_verifier(
        settings.staff_auth,
        dev_key_hex=settings.dev_auth_key.get_secret_value(),
        tenant_id=settings.entra_tenant_id,
        audiences=[a for a in settings.entra_api_audience.split(",") if a],
        require_mfa=settings.entra_require_mfa,
        deployed=settings.env.is_deployed,
    )
    authenticator: StaffAuthenticator = (
        TokenAuthenticator(verifier) if verifier else DenyAllAuthenticator()
    )
    templates = TemplateRegistry()
    prompts = PromptRegistry(settings.prompts_dir)
    receipts = ReceiptKey(settings.receipt_key_bytes())  # one key: wrapper and retriever
    llm = build_llm_client(settings, prompts=prompts, receipts=receipts)
    pseudonymiser = PseudonymiserHttpClient(
        settings.pseudonymizer_url,
        token_source(
            settings.pseudonymizer_token.get_secret_value(),
            scope=settings.pseudonymizer_scope,
            client_id=settings.managed_identity_client_id,
        ),
    )
    watch = DeadlineWatch(sessions)
    gate, agent = wire_intake(
        settings,
        sessions,
        vault,
        pseudonymiser,
        templates,
        prompts,
        llm,
        on_fact=deadline_hook(watch),
        locks=None if url.startswith("sqlite") else PostgresCaseLocks(engine),
    )
    analysis = wire_analysis(
        sessions,
        llm,
        prompts,
        templates,
        receipts,
        _legal_index(),
        vault,
        model_name=(
            settings.azure_openai_chat_deployment
            if settings.llm_provider is LLMProvider.AZURE
            else ("mock-script" if settings.llm_mock_script else "mock")
        ),
    )
    blobs = _blob_store(settings)
    app_audit = AppAudit(SqlAuditLog(sessions, audit_event, mirror=blob_mirror(blobs)))
    documents = DocumentService(
        sessions, blobs, vault, build_processor(settings, pseudonymiser), templates
    )
    return Services(
        settings=settings,
        sessions=sessions,
        vault=vault,
        notifier=notifier,
        authenticator=authenticator,
        links=LinkService(sessions, settings, vault, notifier),
        templates=templates,
        prompts=prompts,
        llm=llm,
        gate=gate,
        agent=agent,
        documents=documents,
        jobs=build_jobs(settings, documents),
        analysis=analysis,
        analysis_jobs=build_analysis_jobs(settings, analysis),
        deadlines=watch,
        audit=app_audit,
        retention=RetentionService(
            sessions,
            vault,
            blobs,
            app_audit,
            retention_days=settings.retention_days,
            stale_days=settings.stale_case_days,
        ),
        exports=ExportService(sessions, vault, blobs, ttl_days=settings.export_ttl_days),
    )


def _legal_index() -> SearchIndex:
    from casepal_legal.factory import build_index
    from casepal_legal.settings import LegalSettings

    return build_index(LegalSettings())


def build_analysis_jobs(settings: ApiSettings, engine: AnalysisEngine) -> AnalysisRunner:
    if settings.jobs == "immediate":
        return ImmediateAnalysis(engine)
    if settings.jobs == "procrastinate":
        from casepal_api.jobs import ProcrastinateAnalysisRunner

        return ProcrastinateAnalysisRunner(settings)
    return InProcessAnalysis(engine)


def _blob_store(settings: ApiSettings) -> BlobStore:
    conn = settings.blob_connection_string.get_secret_value()
    if conn or settings.blob_account_url:
        store = AzureBlobStore(
            connection_string=conn,
            account_url=settings.blob_account_url,
            managed_identity_client_id=settings.managed_identity_client_id,
        )
        if conn:
            store.ensure_containers()  # Azurite; deployed containers come from Bicep (M9)
        return store
    return InMemoryBlobStore()  # ad-hoc runs only


def build_notifier(settings: ApiSettings) -> Notifier:
    if settings.notifier == "acs":
        from casepal_api.notify import AcsNotifier

        return AcsNotifier(
            settings.acs_endpoint,
            token_source(
                "", scope=AcsNotifier.SCOPE, client_id=settings.managed_identity_client_id
            ),
            email_sender=settings.acs_email_sender,
            sms_sender=settings.acs_sms_sender,
        )
    if settings.notifier == "outbox":
        return OutboxDevNotifier(settings.outbox_dir)
    return SmtpDevNotifier(settings.smtp_host, settings.smtp_port, settings.notify_from)


def build_processor(settings: ApiSettings, pseudonymiser: PseudonymiserPort) -> DocumentProcessor:
    scanner: MalwareScanner
    if settings.scanner == "defender":
        store = _blob_store(settings)
        if not isinstance(store, AzureBlobStore):
            raise ValueError("defender scanning needs Azure Blob Storage")
        scanner = DefenderQuarantineScanner(store)
    elif settings.scanner == "clamav":
        scanner = ClamAVScanner(settings.clamav_host)
    else:
        scanner = StubScanner()
    ocr: OcrEngine | None = None
    if settings.ocr == "tesseract":
        ocr = TesseractOcr()
    elif settings.ocr == "azure_di":
        ocr = AzureDocumentIntelligenceOcr(
            settings.document_intelligence_endpoint,
            token_source(
                "",
                scope=AzureDocumentIntelligenceOcr.SCOPE,
                client_id=settings.managed_identity_client_id,
            ),
        )
    return DocumentProcessor(scanner, ocr, pseudonymiser.pseudonymise)


def build_jobs(settings: ApiSettings, documents: DocumentService) -> JobRunner:
    if settings.jobs == "immediate":
        return ImmediateRunner(documents)
    if settings.jobs == "procrastinate":
        from casepal_api.jobs import ProcrastinateRunner

        return ProcrastinateRunner(settings)
    return InProcessRunner(documents)
