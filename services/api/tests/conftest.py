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
from casepal_api.links import LinkService
from casepal_api.main import create_app
from casepal_api.notify import InMemoryNotifier
from casepal_api.services import Services
from casepal_api.settings import ApiSettings
from casepal_api.templates import TemplateRegistry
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


@pytest.fixture
def services(
    api_settings: ApiSettings,
    app_engine: Engine,
    vault_store: VaultStore,
    notifier: InMemoryNotifier,
    dev_auth: DevAuthenticator,
    clock: Clock,
) -> Services:
    sessions: sessionmaker[Session] = sessionmaker(app_engine, expire_on_commit=False)
    return Services(
        settings=api_settings,
        sessions=sessions,
        vault=vault_store,
        notifier=notifier,
        authenticator=dev_auth,
        links=LinkService(sessions, api_settings, vault_store, notifier, now=clock),
        templates=TemplateRegistry(),
    )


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
