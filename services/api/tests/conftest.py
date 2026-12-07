from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.analysis.deadlines import DeadlineWatch
from casepal_api.analysis.wiring import ImmediateAnalysis, wire_analysis
from casepal_api.audit import AppAudit, blob_mirror
from casepal_api.auth import DevAuthenticator, StaffRole
from casepal_api.db import Base, audit_event
from casepal_api.documents import DocumentService, ImmediateRunner
from casepal_api.exports import ExportService
from casepal_api.links import LinkService
from casepal_api.main import create_app
from casepal_api.notify import InMemoryNotifier
from casepal_api.retention import RetentionService
from casepal_api.services import Services, deadline_hook, wire_intake
from casepal_api.settings import ApiSettings
from casepal_api.templates import TemplateRegistry
from casepal_core.audit import SqlAuditLog
from casepal_core.pii import Accepted, FailClosed, Finding
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_docs.blobstore import InMemoryBlobStore
from casepal_docs.processor import DocumentProcessor
from casepal_docs.scanner import StubScanner
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import (
    ChunkDraft,
    Kind,
    LegalDocument,
    SourceId,
    build_chunks,
    chunk_from_json,
)
from casepal_llm import LLMClient
from casepal_llm.testing import hashed_embedding
from casepal_vault.models import audit_event as vault_audit_event
from casepal_vault.policy import (
    AuditEvent,
    InMemoryAuditSink,
    SqlAuditSink,
    VerifiedStaffPolicy,
)
from casepal_vault.store import VaultStore


@dataclass
class Clock:
    current: datetime = field(default_factory=lambda: datetime(2026, 11, 24, 9, 0, tzinfo=UTC))

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> None:
        self.current += timedelta(**delta)


class RecordingSqlSink(InMemoryAuditSink):
    """Vault audit: the real hash-chained table plus an in-memory copy for assertions."""

    def __init__(self, log: SqlAuditLog) -> None:
        super().__init__()
        self._sql = SqlAuditSink(log)
        self.log = log

    def record(self, event: AuditEvent) -> None:
        super().record(event)
        self._sql.record(event)


@pytest.fixture
def audit_sink(vault_engine: Engine) -> RecordingSqlSink:  # overrides the root fixture
    return RecordingSqlSink(SqlAuditLog(sessionmaker(vault_engine), vault_audit_event))


@pytest.fixture
def access_policy(dev_auth: DevAuthenticator) -> VerifiedStaffPolicy:
    """The vault verifies staff tokens itself, as in production (ADR-0022)."""
    return VerifiedStaffPolicy(dev_auth.verifier)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def notifier() -> InMemoryNotifier:
    return InMemoryNotifier()


@pytest.fixture
def app_engine() -> Engine:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def dev_auth() -> DevAuthenticator:
    return DevAuthenticator(secrets.token_bytes(32))


@pytest.fixture
def api_settings() -> ApiSettings:
    return ApiSettings(
        _env_file=None, cookie_secure=False, intake_base_url="https://intake.example"
    )  # type: ignore[call-arg]


@dataclass
class DictionaryPseudonymiser:
    """Test double for the pseudonymiser service: replaces values known to the (real) vault and
    seals the result. ``fail_closed`` simulates a residual hit / outage."""

    vault: VaultStore
    receipts: ReceiptKey
    fail_closed: bool = False
    calls: int = 0

    async def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed:
        self.calls += 1
        if self.fail_closed or "UNSICHER" in text:
            return FailClosed("residual_pii", findings=(Finding("PERSON", 0, 4, "test"),))
        out = text
        matches = self.vault.match(case_id, text)
        for m in reversed(matches):
            out = out[: m.start] + m.token + out[m.end :]
        sealed = self.receipts.seal_pseudonymised(out, case_id)
        return Accepted(
            sealed.text,
            sealed.scope,
            sealed.receipt,
            redactions=tuple((m.start, m.end) for m in matches),
        )


@pytest.fixture
def pseudonymiser(vault_store: VaultStore, receipts: ReceiptKey) -> DictionaryPseudonymiser:
    return DictionaryPseudonymiser(vault_store, receipts)


SNAPSHOT = Path(__file__).resolve().parents[3] / "eval" / "legal_snapshot.json"


def synthetic_decision(text: str, number: str = "KARE900000077") -> LegalDocument:
    """A synthetic BAG decision (file number 9xx/99 does not exist)."""
    return LegalDocument(
        key=f"neuris:{number}",
        source=SourceId.NEURIS,
        kind=Kind.DECISION,
        title="BAG, Urteil vom 12.03.2024 – 2 AZR 977/99",
        url=f"https://testphase.rechtsinformationen.bund.de/v1/rechtsprechung/{number}.html",
        licence="Amtliches Werk (§ 5 UrhG)",
        court="BAG",
        decision_type="Urteil",
        file_numbers=("2 AZR 977/99",),
        decision_date=date(2024, 3, 12),
        chunks=(
            ChunkDraft(
                locator="leitsatz",
                citation="BAG, Urteil vom 12.03.2024 – 2 AZR 977/99",
                heading="Leitsatz",
                text=text,
            ),
        ),
    )


@pytest.fixture
async def legal_index() -> MemoryIndex:
    """Public statutes from the eval snapshot + synthetic decisions, embedded by the mock."""
    chunks = [chunk_from_json(c) for c in json.loads(SNAPSHOT.read_text(encoding="utf-8"))]
    chunks += build_chunks(
        synthetic_decision(
            "Die Klagefrist von drei Wochen nach Zugang gilt für alle Unwirksamkeitsgründe; "
            "der Arbeitnehmer muss innerhalb der Frist Kündigungsschutzklage erheben."
        )
    )
    chunks += build_chunks(
        synthetic_decision(
            "Der Niederlassungsleiter Detlef Ommerborn kündigte ohne Vollmacht; die Klagefrist "
            "wurde gewahrt.",
            number="KARE900000078",
        )
    )
    # same vectors as the mock backend (dim 8), computed directly: no request is recorded
    index = MemoryIndex()
    await index.upsert(
        [c.with_embedding(tuple(hashed_embedding(c.embedding_input, 8))) for c in chunks]
    )
    return index


@pytest.fixture
def services(
    api_settings: ApiSettings,
    app_engine: Engine,
    vault_store: VaultStore,
    notifier: InMemoryNotifier,
    dev_auth: DevAuthenticator,
    clock: Clock,
    pseudonymiser: DictionaryPseudonymiser,
    prompts: PromptRegistry,
    llm: LLMClient,
    blobs: InMemoryBlobStore,
    receipts: ReceiptKey,
    legal_index: MemoryIndex,
) -> Services:
    sessions: sessionmaker[Session] = sessionmaker(app_engine, expire_on_commit=False)
    templates = TemplateRegistry()
    watch = DeadlineWatch(sessions, clock)
    app_audit = AppAudit(SqlAuditLog(sessions, audit_event, mirror=blob_mirror(blobs)))
    gate, agent = wire_intake(
        api_settings,
        sessions,
        vault_store,
        pseudonymiser,
        templates,
        prompts,
        llm,
        on_fact=deadline_hook(watch),
    )
    analysis = wire_analysis(
        sessions, llm, prompts, templates, receipts, legal_index, vault_store, clock=clock
    )
    documents = DocumentService(
        sessions,
        blobs,
        vault_store,
        DocumentProcessor(StubScanner(), None, pseudonymiser.pseudonymise),
        templates,
    )
    return Services(
        settings=api_settings,
        sessions=sessions,
        vault=vault_store,
        notifier=notifier,
        authenticator=dev_auth,
        links=LinkService(sessions, api_settings, vault_store, notifier, now=clock),
        templates=templates,
        prompts=prompts,
        llm=llm,
        gate=gate,
        agent=agent,
        documents=documents,
        jobs=ImmediateRunner(documents),
        analysis=analysis,
        analysis_jobs=ImmediateAnalysis(analysis),
        deadlines=watch,
        audit=app_audit,
        retention=RetentionService(
            sessions,
            vault_store,
            blobs,
            app_audit,
            retention_days=api_settings.retention_days,
            stale_days=api_settings.stale_case_days,
            clock=clock,
        ),
        exports=ExportService(
            sessions, vault_store, blobs, ttl_days=api_settings.export_ttl_days, clock=clock
        ),
    )


@pytest.fixture
def blobs() -> InMemoryBlobStore:
    return InMemoryBlobStore()


@pytest.fixture
def app(api_settings: ApiSettings, services: Services) -> FastAPI:
    return create_app(api_settings, services)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


Auth = Callable[..., dict[str, str]]


@pytest.fixture
def auth(dev_auth: DevAuthenticator) -> Auth:
    def headers(oid: str, *roles: StaffRole) -> dict[str, str]:
        return {"Authorization": f"Bearer {dev_auth.issue(oid, list(roles))}"}

    return headers


# ---- shared intake fixtures ---------------------------------------------------

H = {"X-CasePal-Intake": "1"}
PHONE = "+49 151 98765432"


@dataclass
class Invite:
    case_id: str
    invitation_id: str
    link: str

    @property
    def token(self) -> str:
        return self.link.split("#", 1)[1]


@pytest.fixture
def invite(client: TestClient, auth: Auth) -> Invite:
    lawyer = auth("lawyer-1", StaffRole.HANDLING_LAWYER)
    case_id = client.post("/staff/cases", json={"reference": "2026/0147"}, headers=lawyer).json()[
        "id"
    ]
    for body in (
        {"entity_type": "PERSON", "role": "MANDANT", "value": "Jolanthe Brückner-Hasselbach"},
        {"entity_type": "PHONE", "role": "MANDANT", "value": PHONE},
    ):
        assert (
            client.post(
                f"/staff/cases/{case_id}/participants", json=body, headers=lawyer
            ).status_code
            == 201
        )
    r = client.post(
        f"/staff/cases/{case_id}/invitations",
        json={"recipient": "[PERSON_1]", "channel": "sms", "destination": "[TELEFON_1]"},
        headers=lawyer,
    )
    data = r.json()
    return Invite(case_id, data["id"], data["link"])


def _start(client: TestClient, token: str) -> tuple[int, dict[str, str]]:
    r = client.post("/intake/start", json={"token": token}, headers=H)
    return r.status_code, r.json()


def _login(client: TestClient, notifier: InMemoryNotifier, invite: Invite) -> None:
    status, body = _start(client, invite.token)
    assert status == 200, body
    code = notifier.sent[-1][2]
    r = client.post(
        "/intake/verify", json={"challenge_id": body["challenge_id"], "code": code}, headers=H
    )
    assert r.status_code == 200, r.text


@pytest.fixture
def session(
    client: TestClient,
    auth: Auth,
    notifier: InMemoryNotifier,
    invite: Invite,
) -> Invite:
    lawyer = auth("lawyer-1", StaffRole.HANDLING_LAWYER)
    r = client.post(
        f"/staff/cases/{invite.case_id}/participants",
        json={"entity_type": "PERSON", "role": "VORGESETZTER", "value": "Detlef Ommerborn"},
        headers=lawyer,
    )
    assert r.status_code == 201
    _login(client, notifier, invite)
    return invite
