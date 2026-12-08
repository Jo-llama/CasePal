"""Vault: consistent mapping, matching, encryption at rest, reveal policy, audit, shredding."""

from __future__ import annotations

import secrets

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import sessionmaker

from casepal_core.pii import EntityType, RoleLabel
from casepal_vault.crypto import LocalKeyProvider
from casepal_vault.policy import (
    InMemoryAuditSink,
    Principal,
    PrincipalKind,
    StaticAccessPolicy,
)
from casepal_vault.store import RevealDenied, VaultStore

CASE = "case-v1"
LAWYER = Principal(PrincipalKind.HANDLING_LAWYER, "lawyer-1")
CLIENT = Principal(PrincipalKind.CLIENT_SESSION, "session-1")


@pytest.fixture
def store(vault_store: VaultStore, access_policy: StaticAccessPolicy) -> VaultStore:
    access_policy.lawyers = {CASE: {"lawyer-1"}}
    access_policy.client_sessions = {CASE: {"session-1"}}
    return vault_store


def _texts(store: VaultStore, text_: str) -> list[tuple[str, str]]:
    return [(text_[m.start : m.end], m.token) for m in store.match(CASE, text_)]


def test_register_is_idempotent_and_numbered_by_role(store: VaultStore) -> None:
    client = store.register(
        CASE, EntityType.PERSON, "Jolanthe Brückner-Hasselbach", RoleLabel.MANDANT
    )
    boss = store.register(CASE, EntityType.PERSON, "Detlef Ommerborn", RoleLabel.VORGESETZTER)
    employer = store.register(
        CASE, EntityType.ORGANISATION, "Quellwind Logistik Nord GmbH", RoleLabel.ARBEITGEBER
    )
    witness = store.register(CASE, EntityType.PERSON, "Bartholomäus Quintenbrink")
    assert (client, boss, employer, witness) == (
        "[PERSON_1]",
        "[VORGESETZTER_1]",
        "[ARBEITGEBER_1]",
        "[PERSON_2]",
    )
    assert store.register(CASE, EntityType.PERSON, "jolanthe  BRÜCKNER-hasselbach") == client
    # Same value in another case gets its own numbering.
    assert store.register("case-other", EntityType.PERSON, "Detlef Ommerborn") == "[PERSON_1]"


def test_match_finds_variants(store: VaultStore) -> None:
    store.register(CASE, EntityType.PERSON, "Jolanthe Brückner-Hasselbach", RoleLabel.MANDANT)
    store.register(CASE, EntityType.PERSON, "Detlef Ommerborn", RoleLabel.VORGESETZTER)
    store.register(CASE, EntityType.IBAN, "DE89 3704 0044 0532 0130 00")
    store.register(CASE, EntityType.PHONE, "+49 151 98765432")
    store.register(
        CASE, EntityType.ORGANISATION, "Quellwind Logistik Nord GmbH", RoleLabel.ARBEITGEBER
    )

    found = _texts(
        store,
        "Frau Brueckner-Hasselbach sprach mit Herrn Ommerborns Assistenz bei Quellwind. "
        "IBAN DE89370400440532013000, Tel. 0151 98765432. Hasselbacher Straße bleibt.",
    )
    assert ("Brueckner-Hasselbach", "[PERSON_1]") in found
    assert ("Ommerborns", "[VORGESETZTER_1]") in found
    assert ("Quellwind", "[ARBEITGEBER_1]") in found
    assert ("DE89370400440532013000", "[IBAN_1]") in found
    assert ("0151 98765432", "[TELEFON_1]") in found
    assert all("Hasselbacher" not in t for t, _ in found), "whole words only"


def test_match_prefers_longest_span(store: VaultStore) -> None:
    store.register(
        CASE, EntityType.ORGANISATION, "Quellwind Logistik Nord GmbH", RoleLabel.ARBEITGEBER
    )
    assert _texts(store, "bei der Quellwind Logistik Nord GmbH") == [
        ("Quellwind Logistik Nord GmbH", "[ARBEITGEBER_1]")
    ]


def test_resolve_reuses_only_on_full_variant(store: VaultStore) -> None:
    boss = store.register(CASE, EntityType.PERSON, "Detlef Ommerborn", RoleLabel.VORGESETZTER)
    assert store.resolve_or_create(CASE, EntityType.PERSON, "Herrn Ommerborn") == boss
    assert store.resolve_or_create(CASE, EntityType.PERSON, "Ommerborns") == boss
    # A different person sharing the first name must not be merged.
    assert store.resolve_or_create(CASE, EntityType.PERSON, "Detlef Wiesengrund") != boss


def test_full_name_after_surname_only_is_same_person(store: VaultStore) -> None:
    surname = store.resolve_or_create(CASE, EntityType.PERSON, "Ommerborn")
    assert store.resolve_or_create(CASE, EntityType.PERSON, "Detlef Ommerborn") == surname
    assert _texts(store, "Detlef Ommerborn") == [("Detlef Ommerborn", surname)]


def test_common_words_never_become_variants(store: VaultStore) -> None:
    store.resolve_or_create(CASE, EntityType.PERSON, "Meine Steuer-ID")
    assert _texts(store, "Meine IBAN und meine Adresse") == []


def test_a_role_mailbox_is_not_a_name(store: VaultStore) -> None:
    # Rehearsal: "personal@…" in a letterhead turned the word "Personal" in "Teamleiterin
    # Personal" into an e-mail token. A role mailbox's local part is an ordinary word.
    hr = store.resolve_or_create(CASE, EntityType.EMAIL, "personal@quellwind-logistik.example")
    person = store.resolve_or_create(
        CASE, EntityType.EMAIL, "h.bramsiepe@quellwind-logistik.example"
    )
    assert _texts(store, "Teamleiterin Personal, Abteilung Info") == []
    assert _texts(store, "an personal@quellwind-logistik.example") == [
        ("personal@quellwind-logistik.example", hr)
    ]
    assert _texts(store, "Gruß h.bramsiepe") == [("h.bramsiepe", person)]


def test_values_are_encrypted_at_rest(store: VaultStore, vault_engine: Engine) -> None:
    values = ["Jolanthe Brückner-Hasselbach", "DE89 3704 0044 0532 0130 00"]
    store.register(CASE, EntityType.PERSON, values[0])
    store.register(CASE, EntityType.IBAN, values[1])
    store.store_raw_message(CASE, "msg-1", "Ich bin Jolanthe Brückner-Hasselbach.")
    # Each column's own bytes, kept apart: repr() would write ciphertext as escapes, and an escape
    # such as "\x93" followed by the bytes "704" reads "3704" (a false alarm seen in CI).
    columns: list[bytes] = []
    with vault_engine.connect() as conn:
        for table in ("case_key", "vault_entry", "vault_variant", "raw_message"):
            for row in conn.execute(text(f"SELECT * FROM {table}")):  # noqa: S608 - fixed names
                columns += [v if isinstance(v, bytes) else str(v).encode() for v in row]
    for needle in (b"Jolanthe", b"Hasselbach", b"jolanthe", b"DE89", b"3704"):
        assert not any(needle in column for column in columns)


def test_reveal_policy_and_audit(store: VaultStore, audit_sink: InMemoryAuditSink) -> None:
    token = store.register(CASE, EntityType.PERSON, "Detlef Ommerborn", RoleLabel.VORGESETZTER)
    assert store.reveal(CASE, [token], LAWYER) == {token: "Detlef Ommerborn"}
    assert store.reveal(CASE, [token], CLIENT) == {token: "Detlef Ommerborn"}
    for denied in (
        Principal(PrincipalKind.ASSISTANT, "assistant-1"),
        Principal(PrincipalKind.ADMIN, "admin-1"),
        Principal(PrincipalKind.HANDLING_LAWYER, "lawyer-2"),  # not assigned
        Principal(PrincipalKind.CLIENT_SESSION, "session-2"),  # other session
    ):
        with pytest.raises(RevealDenied):
            store.reveal(CASE, [token], denied)
    with pytest.raises(RevealDenied):
        store.reveal("case-other", [token], LAWYER)
    outcomes = [(e.action, e.outcome, e.actor_kind) for e in audit_sink.events]
    assert outcomes[:2] == [
        ("reveal", "allowed", "handling_lawyer"),
        ("reveal", "allowed", "client_session"),
    ]
    assert [o[1] for o in outcomes[2:]] == ["denied"] * 5
    assert all(e.tokens == (token,) for e in audit_sink.events)


def test_assistant_and_admin_denied_even_if_policy_says_yes(
    vault_engine: Engine, audit_sink: InMemoryAuditSink
) -> None:
    class YesPolicy:
        def can_reveal(self, principal: Principal, case_id: str) -> bool:
            return True

    store = VaultStore(
        sessionmaker(vault_engine, expire_on_commit=False),
        LocalKeyProvider(secrets.token_bytes(32)),
        secrets.token_bytes(32),
        YesPolicy(),
        audit_sink,
    )
    token = store.register(CASE, EntityType.PERSON, "Detlef Ommerborn")
    for kind in (PrincipalKind.ASSISTANT, PrincipalKind.ADMIN):
        with pytest.raises(RevealDenied):
            store.reveal(CASE, [token], Principal(kind, "x"))


def test_raw_messages(store: VaultStore) -> None:
    store.store_raw_message(CASE, "msg-1", "Rohtext mit Ommerborn")
    assert store.read_raw_message(CASE, "msg-1", LAWYER) == "Rohtext mit Ommerborn"
    with pytest.raises(RevealDenied):  # lawyer is not assigned to the other case
        store.read_raw_message("case-other", "msg-1", LAWYER)
    with pytest.raises(RevealDenied):
        store.read_raw_message(CASE, "msg-1", Principal(PrincipalKind.ASSISTANT, "a"))


def test_shredding_removes_everything(store: VaultStore, vault_engine: Engine) -> None:
    token = store.register(CASE, EntityType.PERSON, "Detlef Ommerborn")
    store.store_raw_message(CASE, "msg-1", "Rohtext")
    store.shred_case(CASE, actor="retention-job")
    assert store.match(CASE, "Detlef Ommerborn") == []
    assert store.reveal(CASE, [token], LAWYER) == {}
    with vault_engine.connect() as conn:
        for table in ("case_key", "vault_entry", "vault_variant", "raw_message"):
            count = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar()  # noqa: S608
            assert count == 0, table


def test_wrong_kek_cannot_unwrap() -> None:
    a = LocalKeyProvider(secrets.token_bytes(32))
    b = LocalKeyProvider(secrets.token_bytes(32))
    wrapped = a.wrap(b"k" * 32, CASE)
    assert a.unwrap(wrapped, CASE) == b"k" * 32
    with pytest.raises(Exception):  # noqa: B017, PT011 - cryptography raises InvalidTag
        b.unwrap(wrapped, CASE)
    with pytest.raises(Exception):  # noqa: B017, PT011 - bound to the case ID
        a.unwrap(wrapped, "case-other")
