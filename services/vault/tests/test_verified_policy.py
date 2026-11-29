"""M8 (ADR-0022): the vault verifies staff tokens itself and binds each case to its lawyer."""

from __future__ import annotations

import secrets

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_core.audit import SqlAuditLog
from casepal_core.pii import EntityType, RoleLabel
from casepal_core.staff_tokens import DevTokenVerifier, StaffRole
from casepal_vault.crypto import LocalKeyProvider
from casepal_vault.models import Base, audit_event
from casepal_vault.policy import Principal, PrincipalKind, SqlAuditSink, VerifiedStaffPolicy
from casepal_vault.store import RevealDenied, VaultStore

CASE = "case-m8-1"
LAWYER = PrincipalKind.HANDLING_LAWYER


@pytest.fixture
def dev() -> DevTokenVerifier:
    return DevTokenVerifier(secrets.token_bytes(32))


@pytest.fixture
def store(dev: DevTokenVerifier) -> VaultStore:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    vault = VaultStore(
        sessions,
        LocalKeyProvider(secrets.token_bytes(32)),
        secrets.token_bytes(32),
        VerifiedStaffPolicy(dev),
        SqlAuditSink(SqlAuditLog(sessions, audit_event)),
    )
    vault.register(CASE, EntityType.PERSON, "Detlef Ommerborn", RoleLabel.VORGESETZTER)
    return vault


def _lawyer(dev: DevTokenVerifier, oid: str, *roles: StaffRole) -> Principal:
    token = dev.issue(oid, list(roles or (StaffRole.HANDLING_LAWYER,)))
    return Principal(LAWYER, oid, token)


def test_bound_lawyer_with_valid_token_may_reveal(store: VaultStore, dev: DevTokenVerifier) -> None:
    lawyer = _lawyer(dev, "lawyer-1")
    assert store.bind_owner(CASE, lawyer) == "lawyer-1"
    assert store.bind_owner(CASE, lawyer) == "lawyer-1"  # idempotent
    assert store.reveal(CASE, ["[VORGESETZTER_1]"], lawyer) == {
        "[VORGESETZTER_1]": "Detlef Ommerborn"
    }


@pytest.mark.parametrize(
    "case",
    ["no_token", "forged", "other_lawyer", "wrong_subject", "assistant_role", "app_token"],
)
def test_reveal_is_refused(store: VaultStore, dev: DevTokenVerifier, case: str) -> None:
    store.bind_owner(CASE, _lawyer(dev, "lawyer-1"))
    principal = {
        "no_token": Principal(LAWYER, "lawyer-1"),
        "forged": Principal(
            LAWYER,
            "lawyer-1",
            DevTokenVerifier(secrets.token_bytes(32)).issue(
                "lawyer-1", [StaffRole.HANDLING_LAWYER]
            ),
        ),
        "other_lawyer": _lawyer(dev, "lawyer-2"),
        "wrong_subject": Principal(LAWYER, "lawyer-1", _lawyer(dev, "lawyer-2").proof),
        "assistant_role": _lawyer(dev, "lawyer-1", StaffRole.ASSISTANT),
        "app_token": Principal(
            LAWYER, "lawyer-1", dev.issue("lawyer-1", [StaffRole.HANDLING_LAWYER], app=True)
        ),
    }[case]
    with pytest.raises(RevealDenied):
        store.reveal(CASE, ["[VORGESETZTER_1]"], principal)


def test_unbound_case_reveals_nothing_and_binding_is_exclusive(
    store: VaultStore, dev: DevTokenVerifier
) -> None:
    with pytest.raises(RevealDenied):
        store.reveal(CASE, ["[VORGESETZTER_1]"], _lawyer(dev, "lawyer-1"))
    store.bind_owner(CASE, _lawyer(dev, "lawyer-1"))
    with pytest.raises(RevealDenied):
        store.bind_owner(CASE, _lawyer(dev, "lawyer-2"))  # no silent takeover
    with pytest.raises(RevealDenied):
        store.bind_owner("case-x", Principal(LAWYER, "lawyer-3"))  # binding needs a token


def test_client_session_still_works(store: VaultStore) -> None:
    session = Principal(PrincipalKind.CLIENT_SESSION, "invitation-1")
    assert store.reveal(CASE, ["[VORGESETZTER_1]"], session)["[VORGESETZTER_1]"]


def test_export_keys(store: VaultStore, dev: DevTokenVerifier) -> None:
    lawyer = _lawyer(dev, "lawyer-1")
    store.bind_owner(CASE, lawyer)
    key = secrets.token_bytes(32)
    wrapped = store.wrap_export_key(CASE, "export-1", key)
    integration = Principal(
        PrincipalKind.EXPORT_INTEGRATION,
        "dms-app-1",
        dev.issue("dms-app-1", [StaffRole.EXPORT_READ], app=True),
    )
    assert store.unwrap_export_key(CASE, "export-1", wrapped, integration) == key
    assert store.unwrap_export_key(CASE, "export-1", wrapped, lawyer) == key
    user_token = Principal(
        PrincipalKind.EXPORT_INTEGRATION,
        "dms-app-1",
        dev.issue("dms-app-1", [StaffRole.EXPORT_READ]),
    )
    with pytest.raises(RevealDenied):
        store.unwrap_export_key(CASE, "export-1", wrapped, user_token)
    with pytest.raises(RevealDenied):  # wrong purpose: an export key is not a document key
        store.unwrap_document_key(CASE, "export-1", wrapped, lawyer)
    with pytest.raises(RevealDenied):
        store.reveal(CASE, ["[VORGESETZTER_1]"], integration)  # integration never reveals


def test_every_attempt_is_in_the_hash_chain(store: VaultStore, dev: DevTokenVerifier) -> None:
    store.bind_owner(CASE, _lawyer(dev, "lawyer-1"))
    store.reveal(CASE, ["[VORGESETZTER_1]"], _lawyer(dev, "lawyer-1"))
    with pytest.raises(RevealDenied):
        store.reveal(CASE, ["[VORGESETZTER_1]"], _lawyer(dev, "lawyer-2"))
    sink = store.audit_sink
    assert isinstance(sink, SqlAuditSink)
    events = sink.log.list(case_id=CASE)
    assert [(e["action"], e["outcome"], e["actor_id"]) for e in events] == [
        ("owner.bind", "allowed", "lawyer-1"),
        ("reveal", "allowed", "lawyer-1"),
        ("reveal", "denied", "lawyer-2"),
    ]
    assert events[1]["details"] == {"tokens": ["[VORGESETZTER_1]"]}
    assert "Ommerborn" not in str(events)
    assert sink.log.verify().ok


def test_shredding_removes_the_binding(store: VaultStore, dev: DevTokenVerifier) -> None:
    store.bind_owner(CASE, _lawyer(dev, "lawyer-1"))
    store.shred_case(CASE, actor="retention")
    assert store.owner(CASE) is None
