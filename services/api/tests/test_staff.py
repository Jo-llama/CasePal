"""Staff API: roles, case access, structured capture, invitations (brief §5)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from casepal_api.auth import StaffRole
from casepal_vault.store import VaultStore

from .conftest import Auth

LAWYER = StaffRole.HANDLING_LAWYER
ASSISTANT = StaffRole.ASSISTANT
ADMIN = StaffRole.ADMIN


def _new_case(client: TestClient, auth: Auth, oid: str = "lawyer-1") -> str:
    r = client.post("/staff/cases", json={"reference": "2026/0147"}, headers=auth(oid, LAWYER))
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _participant(client: TestClient, auth: Auth, case_id: str, body: dict[str, Any]) -> str:
    r = client.post(
        f"/staff/cases/{case_id}/participants", json=body, headers=auth("lawyer-1", LAWYER)
    )
    assert r.status_code == 201, r.text
    return str(r.json()["token"])


def test_staff_endpoints_require_a_valid_token(client: TestClient) -> None:
    assert client.get("/staff/cases").status_code == 401
    assert (
        client.get("/staff/cases", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    )


def test_only_handling_lawyers_create_cases(client: TestClient, auth: Auth) -> None:
    for role in (ASSISTANT, ADMIN):
        r = client.post("/staff/cases", json={"reference": "2026/1"}, headers=auth("u", role))
        assert r.status_code == 403
    assert _new_case(client, auth)


def test_reference_cannot_hold_a_name(client: TestClient, auth: Auth) -> None:
    r = client.post(
        "/staff/cases",
        json={"reference": "Brückner ./. Quellwind"},
        headers=auth("lawyer-1", LAWYER),
    )
    assert r.status_code == 422


def test_structured_capture_keeps_real_values_out_of_the_app_db(
    client: TestClient, auth: Auth, app_engine: Engine, vault_store: VaultStore
) -> None:
    case_id = _new_case(client, auth)
    client_token = _participant(
        client,
        auth,
        case_id,
        {"entity_type": "PERSON", "role": "MANDANT", "value": "Jolanthe Brückner-Hasselbach"},
    )
    phone_token = _participant(
        client,
        auth,
        case_id,
        {"entity_type": "PHONE", "role": "MANDANT", "value": "+49 151 98765432"},
    )
    boss = _participant(
        client,
        auth,
        case_id,
        {"entity_type": "PERSON", "role": "VORGESETZTER", "value": "Detlef Ommerborn"},
    )
    assert (client_token, phone_token, boss) == ("[PERSON_1]", "[TELEFON_1]", "[VORGESETZTER_1]")

    detail = client.get(f"/staff/cases/{case_id}", headers=auth("lawyer-1", LAWYER)).json()
    assert [p["token"] for p in detail["participants"]] == [client_token, phone_token, boss]
    assert "Jolanthe" not in str(detail)

    dump = ""
    with app_engine.connect() as conn:
        for (table,) in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'")):
            for row in conn.execute(text(f'SELECT * FROM "{table}"')):  # noqa: S608 - table names
                dump += repr(tuple(row))
    for value in ("Jolanthe", "Brückner", "98765432", "Ommerborn"):
        assert value not in dump
    assert vault_store.match(case_id, "Herr Ommerborn")  # but the vault knows them


def test_case_access_is_per_assignment(client: TestClient, auth: Auth) -> None:
    case_id = _new_case(client, auth)
    other_lawyer = auth("lawyer-2", LAWYER)
    assert client.get(f"/staff/cases/{case_id}", headers=other_lawyer).status_code == 404
    r = client.post(
        f"/staff/cases/{case_id}/participants",
        json={"entity_type": "PERSON", "value": "X Y"},
        headers=other_lawyer,
    )
    assert r.status_code == 404
    assert client.get("/staff/cases", headers=other_lawyer).json() == {"cases": []}
    # Admin: configuration only, no case content.
    assert client.get(f"/staff/cases/{case_id}", headers=auth("admin-1", ADMIN)).status_code == 404
    assert client.get("/staff/cases", headers=auth("admin-1", ADMIN)).status_code == 403


def test_assistant_reads_but_cannot_write(client: TestClient, auth: Auth) -> None:
    case_id = _new_case(client, auth)
    assistant = auth("assistant-1", ASSISTANT)
    assert (
        client.get(f"/staff/cases/{case_id}", headers=assistant).status_code == 404
    )  # not yet assigned
    r = client.post(
        f"/staff/cases/{case_id}/assignments",
        json={"oid": "assistant-1", "role": "assistant"},
        headers=auth("lawyer-1", LAWYER),
    )
    assert r.status_code == 201
    assert client.get(f"/staff/cases/{case_id}", headers=assistant).status_code == 200
    assert [
        c["my_role"] for c in client.get("/staff/cases", headers=assistant).json()["cases"]
    ] == ["assistant"]
    r = client.post(
        f"/staff/cases/{case_id}/participants",
        json={"entity_type": "PERSON", "value": "X Y"},
        headers=assistant,
    )
    assert r.status_code == 404
    r = client.post(
        f"/staff/cases/{case_id}/invitations",
        json={"recipient": "[PERSON_1]", "channel": "sms", "destination": "[TELEFON_1]"},
        headers=assistant,
    )
    assert r.status_code == 404


def test_invitation_validates_recipient_and_channel(client: TestClient, auth: Auth) -> None:
    case_id = _new_case(client, auth)
    _participant(
        client,
        auth,
        case_id,
        {"entity_type": "PERSON", "role": "MANDANT", "value": "Jolanthe Brückner-Hasselbach"},
    )
    _participant(
        client,
        auth,
        case_id,
        {"entity_type": "PERSON", "role": "VORGESETZTER", "value": "Detlef Ommerborn"},
    )
    _participant(
        client,
        auth,
        case_id,
        {"entity_type": "EMAIL", "role": "MANDANT", "value": "jolanthe.brueckner@example.org"},
    )
    lawyer = auth("lawyer-1", LAWYER)
    bad = [
        {
            "recipient": "[VORGESETZTER_1]",
            "channel": "email",
            "destination": "[EMAIL_1]",
        },  # not the client
        {
            "recipient": "[PERSON_1]",
            "channel": "sms",
            "destination": "[EMAIL_1]",
        },  # wrong channel type
        {"recipient": "[PERSON_9]", "channel": "email", "destination": "[EMAIL_1]"},  # unknown
    ]
    for body in bad:
        assert (
            client.post(
                f"/staff/cases/{case_id}/invitations", json=body, headers=lawyer
            ).status_code
            == 422
        )
    r = client.post(
        f"/staff/cases/{case_id}/invitations",
        json={"recipient": "[PERSON_1]", "channel": "email", "destination": "[EMAIL_1]"},
        headers=lawyer,
    )
    assert r.status_code == 201
