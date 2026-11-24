"""Service container: everything the routes need, built once per app (tests inject fakes)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.auth import DenyAllAuthenticator, DevAuthenticator, StaffAuthenticator
from casepal_api.db import Base
from casepal_api.links import LinkService
from casepal_api.notify import Notifier, OutboxDevNotifier, SmtpDevNotifier
from casepal_api.settings import ApiSettings
from casepal_api.templates import TemplateRegistry
from casepal_core.pii import EntityType, RoleLabel
from casepal_vault.policy import Principal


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


@dataclass
class Services:
    settings: ApiSettings
    sessions: sessionmaker[Session]
    vault: ApiVault
    notifier: Notifier
    authenticator: StaffAuthenticator
    links: LinkService
    templates: TemplateRegistry


def build_services(settings: ApiSettings) -> Services:
    url = settings.app_database_url
    if url.startswith("sqlite"):
        engine = create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)  # ad-hoc local runs; Postgres uses Alembic
    else:
        engine = create_engine(url, pool_pre_ping=True)
    sessions = sessionmaker(engine, expire_on_commit=False)

    from casepal_vault.client import VaultApiClient

    vault = VaultApiClient(settings.vault_url, settings.vault_token.get_secret_value())
    if settings.env.is_deployed:
        # M8: Entra ID authenticator; M9: Azure Communication Services notifier.
        raise NotImplementedError("deployed staff auth and notifications arrive in M8/M9")
    notifier: Notifier = (
        OutboxDevNotifier(settings.outbox_dir)
        if settings.notifier == "outbox"
        else SmtpDevNotifier(settings.smtp_host, settings.smtp_port, settings.notify_from)
    )
    key = settings.dev_auth_key.get_secret_value()
    authenticator: StaffAuthenticator = (
        DevAuthenticator(bytes.fromhex(key)) if key else DenyAllAuthenticator()
    )
    return Services(
        settings=settings,
        sessions=sessions,
        vault=vault,
        notifier=notifier,
        authenticator=authenticator,
        links=LinkService(sessions, settings, vault, notifier),
        templates=TemplateRegistry(),
    )
