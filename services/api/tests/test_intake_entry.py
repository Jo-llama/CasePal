"""Client links, one-time codes, sessions, drafts, single submission (brief §5)."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from casepal_api.auth import StaffRole
from casepal_api.notify import InMemoryNotifier
from casepal_core.logging import configure_logging
from casepal_vault.policy import InMemoryAuditSink

from .conftest import Auth, Clock

H = {"X-CasePal-Intake": "1"}
LAWYER = StaffRole.HANDLING_LAWYER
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
    lawyer = auth("lawyer-1", LAWYER)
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


def test_link_format_and_storage(invite: Invite, app_engine: Engine) -> None:
    assert invite.link.startswith("https://intake.example/i#")  # token in the fragment
    assert len(invite.token) >= 43  # 256 bits, base64url
    with app_engine.connect() as conn:
        dump = repr(conn.execute(text("SELECT * FROM client_invitation")).all())
    assert invite.token not in dump


def test_full_entry_flow(client: TestClient, notifier: InMemoryNotifier, invite: Invite) -> None:
    status, body = _start(client, invite.token)
    assert status == 200
    assert body["channel"] == "sms"
    assert "98765432" not in json.dumps(body)  # the client page never sees the number
    channel, destination, code = notifier.sent[-1]
    assert (channel, destination) == ("sms", PHONE)  # sent to the real number from the vault
    r = client.post(
        "/intake/verify", json={"challenge_id": body["challenge_id"], "code": code}, headers=H
    )
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie or "SameSite=Strict" in cookie
    info = client.get("/intake/session", headers=H).json()
    assert info["template_id"] == "kuendigung"
    assert info["title"] == "Arbeitsrecht – Kündigung"


def test_intake_requires_custom_header(client: TestClient, invite: Invite) -> None:
    assert client.post("/intake/start", json={"token": invite.token}).status_code == 403


def test_contact_reveal_is_audited(
    client: TestClient, invite: Invite, audit_sink: InMemoryAuditSink
) -> None:
    _start(client, invite.token)
    (event,) = [e for e in audit_sink.events if e.action == "reveal_contact"]
    assert (event.outcome, event.actor_kind, event.tokens) == (
        "allowed",
        "notifier",
        ("[TELEFON_1]",),
    )


def test_draft_roundtrip_is_encrypted_in_the_vault(
    client: TestClient,
    notifier: InMemoryNotifier,
    invite: Invite,
    app_engine: Engine,
    vault_engine: Engine,
) -> None:
    _login(client, notifier, invite)
    draft = {"beschreibung": "Herr Ommerborn hat mir am 3. November gekündigt."}
    assert client.put("/intake/draft", json={"data": draft}, headers=H).status_code == 200
    assert client.get("/intake/draft", headers=H).json() == {"data": draft}
    for engine in (app_engine, vault_engine):
        with engine.connect() as conn:
            tables = [
                t
                for (t,) in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
            ]
            dump = "".join(repr(conn.execute(text(f'SELECT * FROM "{t}"')).all()) for t in tables)  # noqa: S608
        assert "Ommerborn" not in dump


@pytest.mark.parametrize("case", ["random", "revoked", "expired", "submitted"])
def test_unusable_links_look_identical(
    case: str,
    client: TestClient,
    auth: Auth,
    notifier: InMemoryNotifier,
    invite: Invite,
    clock: Clock,
) -> None:
    token = invite.token
    if case == "random":
        token = "x" * 43
    elif case == "revoked":
        client.post(
            f"/staff/cases/{invite.case_id}/invitations/{invite.invitation_id}/revoke",
            headers=auth("lawyer-1", LAWYER),
        )
    elif case == "expired":
        clock.advance(days=7, seconds=1)
    elif case == "submitted":
        _login(client, notifier, invite)
        assert (
            client.post(
                "/intake/confirm", json={"fact_ids": [], "confirmed": True}, headers=H
            ).status_code
            == 200
        )
    assert _start(client, token) == (404, {"detail": "link_invalid"})


def test_new_link_revokes_the_old_one(client: TestClient, auth: Auth, invite: Invite) -> None:
    r = client.post(
        f"/staff/cases/{invite.case_id}/invitations",
        json={"recipient": "[PERSON_1]", "channel": "sms", "destination": "[TELEFON_1]"},
        headers=auth("lawyer-1", LAWYER),
    )
    assert _start(client, invite.token)[0] == 404
    assert _start(client, r.json()["link"].split("#")[1])[0] == 200


def test_code_sending_is_rate_limited(client: TestClient, invite: Invite, clock: Clock) -> None:
    assert [_start(client, invite.token)[0] for _ in range(4)] == [200, 200, 200, 429]
    clock.advance(minutes=16)
    assert _start(client, invite.token)[0] == 200


def test_wrong_codes(client: TestClient, notifier: InMemoryNotifier, invite: Invite) -> None:
    _, body = _start(client, invite.token)
    code = notifier.sent[-1][2]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        r = client.post(
            "/intake/verify", json={"challenge_id": body["challenge_id"], "code": wrong}, headers=H
        )
        assert r.status_code == 400
    # After 5 tries the code is dead, even the right one.
    r = client.post(
        "/intake/verify", json={"challenge_id": body["challenge_id"], "code": code}, headers=H
    )
    assert r.status_code == 400


def test_lockout_after_repeated_failures(
    client: TestClient, notifier: InMemoryNotifier, invite: Invite, clock: Clock
) -> None:
    for _ in range(2):  # 2 codes x 5 wrong = 10 failures → lock
        _, body = _start(client, invite.token)
        for _ in range(5):
            client.post(
                "/intake/verify",
                json={"challenge_id": body["challenge_id"], "code": "abcdef"},
                headers=H,
            )
    assert _start(client, invite.token) == (423, {"detail": "locked"})
    clock.advance(minutes=31)
    assert _start(client, invite.token)[0] == 200


def test_expired_code(
    client: TestClient, notifier: InMemoryNotifier, invite: Invite, clock: Clock
) -> None:
    _, body = _start(client, invite.token)
    clock.advance(minutes=11)
    r = client.post(
        "/intake/verify",
        json={"challenge_id": body["challenge_id"], "code": notifier.sent[-1][2]},
        headers=H,
    )
    assert r.status_code == 400


def test_session_idle_and_absolute_timeout(
    client: TestClient, notifier: InMemoryNotifier, invite: Invite, clock: Clock
) -> None:
    _login(client, notifier, invite)
    clock.advance(minutes=16)
    assert client.get("/intake/session", headers=H).status_code == 401
    _login(client, notifier, invite)
    for _ in range(5):  # active every 10 minutes …
        clock.advance(minutes=10)
        assert client.get("/intake/session", headers=H).status_code == 200
    clock.advance(minutes=10)  # … but 60 minutes after login it ends
    assert client.get("/intake/session", headers=H).status_code == 401


def test_revocation_ends_active_sessions(
    client: TestClient, auth: Auth, notifier: InMemoryNotifier, invite: Invite
) -> None:
    _login(client, notifier, invite)
    client.post(
        f"/staff/cases/{invite.case_id}/invitations/{invite.invitation_id}/revoke",
        headers=auth("lawyer-1", LAWYER),
    )
    assert client.get("/intake/session", headers=H).status_code == 401


def test_single_submission(
    client: TestClient, notifier: InMemoryNotifier, invite: Invite, auth: Auth
) -> None:
    _login(client, notifier, invite)
    assert (
        client.post(
            "/intake/confirm", json={"fact_ids": [], "confirmed": True}, headers=H
        ).status_code
        == 200
    )
    assert client.get("/intake/session", headers=H).status_code == 401
    assert (
        client.post(
            "/intake/confirm", json={"fact_ids": [], "confirmed": True}, headers=H
        ).status_code
        == 401
    )
    detail = client.get(f"/staff/cases/{invite.case_id}", headers=auth("lawyer-1", LAWYER)).json()
    assert detail["status"] == "submitted"


def test_logout(client: TestClient, notifier: InMemoryNotifier, invite: Invite) -> None:
    _login(client, notifier, invite)
    assert client.post("/intake/logout", headers=H).status_code == 200
    assert client.get("/intake/session", headers=H).status_code == 401


def test_logs_hold_no_secrets(
    client: TestClient, notifier: InMemoryNotifier, invite: Invite
) -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    _login(client, notifier, invite)
    client.put("/intake/draft", json={"data": {"x": "Herr Ommerborn"}}, headers=H)
    logs = stream.getvalue()
    code = notifier.sent[-1][2]
    for secret in (invite.token, code, "98765432", "Ommerborn", "Jolanthe"):
        assert secret not in logs
    assert "otp.sent" in logs
    assert "session.started" in logs
    assert '"route": "/intake/verify"' in logs  # route templates, not "unmatched"
