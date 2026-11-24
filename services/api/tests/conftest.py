from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.auth import DevAuthenticator, StaffRole
from casepal_api.db import Base
from casepal_api.documents import DocumentService, ImmediateRunner
from casepal_api.links import LinkService
from casepal_api.main import create_app
from casepal_api.notify import InMemoryNotifier
from casepal_api.services import Services, wire_intake
from casepal_api.settings import ApiSettings
from casepal_api.templates import TemplateRegistry
from casepal_core.pii import Accepted, FailClosed, Finding
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_docs.blobstore import InMemoryBlobStore
from casepal_docs.processor import DocumentProcessor
from casepal_docs.scanner import StubScanner
from casepal_llm import LLMClient
from casepal_vault.policy import TrustedCallerPolicy
from casepal_vault.store import VaultStore


@dataclass
class Clock:
    current: datetime = field(default_factory=lambda: datetime(2026, 11, 24, 9, 0, tzinfo=UTC))

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> None:
        self.current += timedelta(**delta)


@pytest.fixture
def access_policy() -> TrustedCallerPolicy:  # overrides the root fixture (interim policy, M8)
    return TrustedCallerPolicy()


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
) -> Services:
    sessions: sessionmaker[Session] = sessionmaker(app_engine, expire_on_commit=False)
    templates = TemplateRegistry()
    gate, agent = wire_intake(
        api_settings, sessions, vault_store, pseudonymiser, templates, prompts, llm
    )
    documents = DocumentService(
        sessions,
        blobs,
        vault_store,
        DocumentProcessor(StubScanner(), None, pseudonymiser.pseudonymise),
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
