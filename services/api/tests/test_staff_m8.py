"""M8: vault-verified reveals, audit, retention, export API, admin (synthetic data only)."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from casepal_api.auth import DevAuthenticator, StaffRole
from casepal_api.services import Services
from casepal_api.settings import ApiSettings
from casepal_core.sealed import ReceiptKey
from casepal_docs.blobstore import InMemoryBlobStore
from casepal_vault.store import VaultStore

from .conftest import Auth, Clock, Invite
from .test_analysis import _add_facts, _confirm

LAWYER = StaffRole.HANDLING_LAWYER
ASSISTANT = StaffRole.ASSISTANT
ADMIN = StaffRole.ADMIN
NAMES = ["Jolanthe Brückner-Hasselbach", "Detlef Ommerborn", "Ommerborn", "Brückner"]


@pytest.fixture
def reported(
    client: TestClient, session: Invite, services: Services, receipts: ReceiptKey
) -> Invite:
    _add_facts(services, receipts, session.case_id)
    _confirm(client)
    return session


def _report_id(client: TestClient, auth: Auth, case_id: str) -> str:
    reports = client.get(
        f"/staff/cases/{case_id}/reports", headers=auth("lawyer-1", LAWYER)
    ).json()["reports"]
    return str(reports[0]["id"])


def _assign_assistant(client: TestClient, auth: Auth, case_id: str) -> None:
    r = client.post(
        f"/staff/cases/{case_id}/assignments",
        json={"oid": "assistant-1", "role": "assistant"},
        headers=auth("lawyer-1", LAWYER),
    )
    assert r.status_code == 201


# ---- tokens and owner binding ---------------------------------------------------------------


def test_case_is_bound_to_its_lawyer_in_the_vault(invite: Invite, vault_store: VaultStore) -> None:
    assert vault_store.owner(invite.case_id) == "lawyer-1"


def test_app_tokens_cannot_use_staff_routes(client: TestClient, dev_auth: DevAuthenticator) -> None:
    app_token = dev_auth.issue("lawyer-1", [LAWYER], app=True)
    r = client.get("/staff/cases", headers={"Authorization": f"Bearer {app_token}"})
    assert r.status_code == 403


def test_me(client: TestClient, auth: Auth) -> None:
    me = client.get("/staff/me", headers=auth("lawyer-1", LAWYER, ASSISTANT)).json()
    assert me == {"oid": "lawyer-1", "roles": ["Assistant", "HandlingLawyer"]}


# ---- views ------------------------------------------------------------------------------------


def test_facts_and_messages_real_only_for_the_lawyer(
    client: TestClient, auth: Auth, reported: Invite
) -> None:
    case_id = reported.case_id
    _assign_assistant(client, auth, case_id)
    lawyer, assistant = auth("lawyer-1", LAWYER), auth("assistant-1", ASSISTANT)
    pseudo = client.get(f"/staff/cases/{case_id}/facts", headers=assistant).json()
    text = json.dumps(pseudo, ensure_ascii=False)
    assert "[VORGESETZTER_1]" in text
    assert not any(n in text for n in NAMES)
    labels = {f["key"]: f["label"] for f in pseudo["facts"]}
    assert labels["zugang_datum"] == "Zugang der Kündigung"
    for path in ("facts", "messages"):
        url = f"/staff/cases/{case_id}/{path}"
        assert client.get(url, params={"view": "real"}, headers=assistant).status_code == 404
        assert client.get(url, params={"view": "real"}, headers=lawyer).status_code == 200
    real = client.get(f"/staff/cases/{case_id}/facts", params={"view": "real"}, headers=lawyer)
    assert "Detlef Ommerborn" in real.text


# ---- audit ----------------------------------------------------------------------------------


def test_case_audit_merges_both_chains_without_names(
    client: TestClient, auth: Auth, reported: Invite
) -> None:
    case_id = reported.case_id
    lawyer = auth("lawyer-1", LAWYER)
    report_id = _report_id(client, auth, case_id)
    client.get(f"/staff/cases/{case_id}/reports/{report_id}", params={"view": "real"},
               headers=lawyer)  # fmt: skip
    events = client.get(f"/staff/cases/{case_id}/audit", headers=lawyer).json()["events"]
    seen = {(e["source"], e["action"]) for e in events}
    for expected in [
        ("vault", "owner.bind"),
        ("app", "case.created"),
        ("app", "participant.added"),
        ("app", "invitation.created"),
        ("vault", "reveal"),
        ("app", "report.viewed_real"),
    ]:
        assert expected in seen, expected
    raw = json.dumps(events, ensure_ascii=False)
    assert not any(n in raw for n in NAMES)
    viewed = next(e for e in events if e["action"] == "report.viewed_real")
    assert viewed["actor_id"] == "lawyer-1"
    assert "[VORGESETZTER_1]" in viewed["details"]["tokens"]
    _assign_assistant(client, auth, case_id)
    assistant = auth("assistant-1", ASSISTANT)
    assert client.get(f"/staff/cases/{case_id}/audit", headers=assistant).status_code == 404


def test_admin_sees_audit_but_no_case_content(
    client: TestClient, auth: Auth, reported: Invite
) -> None:
    admin = auth("admin-1", ADMIN)
    events = client.get("/admin/audit", headers=admin).json()["events"]
    assert any(e["action"] == "case.created" for e in events)
    verify = client.get("/admin/audit/verify", headers=admin).json()
    assert verify["app"]["ok"] is True
    assert verify["vault"]["ok"] is True
    overview = client.get("/admin/overview", headers=admin).json()
    assert overview["cases_by_status"]["report_ready"] == 1
    assert overview["config"]["retention_days"] == 183
    case_id = reported.case_id
    assert client.get(f"/staff/cases/{case_id}", headers=admin).status_code == 404
    assert client.get("/staff/cases", headers=admin).status_code == 403
    assert client.get("/admin/audit", headers=auth("lawyer-1", LAWYER)).status_code == 403


def test_audit_is_mirrored_to_blob_storage(
    client: TestClient, auth: Auth, invite: Invite, blobs: InMemoryBlobStore
) -> None:
    mirrored = [name for (container, name) in blobs.blobs if container == "audit"]
    assert mirrored
    assert all(name.startswith("app/") for name in mirrored)


# ---- retention --------------------------------------------------------------------------------


def test_close_reopen_and_purge(
    client: TestClient,
    auth: Auth,
    reported: Invite,
    services: Services,
    vault_store: VaultStore,
    blobs: InMemoryBlobStore,
    clock: Clock,
) -> None:
    case_id = reported.case_id
    lawyer = auth("lawyer-1", LAWYER)
    closed = client.post(f"/staff/cases/{case_id}/close", json={}, headers=lawyer).json()
    assert closed["purge_after"].startswith("2027-05-26")  # 24.11.2026 + 183 days
    assert client.post(f"/staff/cases/{case_id}/reopen", headers=lawyer).status_code == 200
    assert client.get(f"/staff/cases/{case_id}", headers=lawyer).json()["status"] == "report_ready"
    client.post(f"/staff/cases/{case_id}/close", json={"purge_in_days": 0}, headers=lawyer)
    assert services.retention is not None
    stats = services.retention.run()
    assert stats.purged == [case_id]
    assert client.get(f"/staff/cases/{case_id}", headers=lawyer).status_code == 404
    assert vault_store.tokens(case_id) == []  # crypto-shredded
    assert vault_store.owner(case_id) is None
    assert not [n for (c, n) in blobs.blobs if c in ("originals", "redacted", "exports")
                and n.startswith(case_id)]  # fmt: skip
    assert services.audit is not None
    purged = services.audit.log.list(case_id=case_id, action="case.purged")
    assert purged[0]["details"]["reason"] == "retention"
    assert services.audit.log.verify().ok  # the audit chain survives the purge


def test_stale_intakes_are_purged(
    client: TestClient, auth: Auth, invite: Invite, services: Services, clock: Clock
) -> None:
    assert services.retention is not None
    assert services.retention.run().purged == []
    # created_at is set by the database (wall clock); jump the test clock past it + 181 days
    clock.current = datetime.now(UTC) + timedelta(days=181)
    assert services.retention.run().purged == [invite.case_id]


# ---- export API --------------------------------------------------------------------------------


def _integration(dev_auth: DevAuthenticator, *roles: StaffRole, app: bool = True) -> dict[str, str]:
    token = dev_auth.issue("dms-app-1", list(roles or (StaffRole.EXPORT_READ,)), app=app)
    return {"Authorization": f"Bearer {token}"}


def test_export_release_fetch_ack(
    client: TestClient,
    auth: Auth,
    reported: Invite,
    dev_auth: DevAuthenticator,
    blobs: InMemoryBlobStore,
) -> None:
    case_id = reported.case_id
    lawyer = auth("lawyer-1", LAWYER)
    report_id = _report_id(client, auth, case_id)
    released = client.post(
        f"/staff/cases/{case_id}/exports", json={"report_id": report_id}, headers=lawyer
    )
    assert released.status_code == 201, released.text
    export_id = released.json()["id"]
    stored = blobs.blobs[("exports", f"{case_id}/{export_id}.zip.enc")]
    assert b"Ommerborn" not in stored  # encrypted at rest

    dms = _integration(dev_auth)
    listed = client.get("/export/v1/packages", headers=dms).json()["packages"]
    assert [(p["id"], p["case_reference"]) for p in listed] == [(export_id, "2026/0147")]
    package = client.get(f"/export/v1/packages/{export_id}", headers=dms)
    assert package.status_code == 200
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        names = set(archive.namelist())
        report = json.loads(archive.read("report.json"))
        manifest = json.loads(archive.read("manifest.json"))
    assert names == {"manifest.json", "report.json", "report.pdf", "report.docx"}
    assert "Detlef Ommerborn" in json.dumps(report, ensure_ascii=False)  # system of record
    assert manifest["report_id"] == report_id
    assert set(manifest["files"]) == {"report.json", "report.pdf", "report.docx"}

    lawyer_copy = client.get(f"/staff/cases/{case_id}/exports/{export_id}/download", headers=lawyer)
    assert lawyer_copy.content == package.content
    assert client.post(f"/export/v1/packages/{export_id}/ack", headers=dms).status_code == 200
    assert client.get(f"/export/v1/packages/{export_id}", headers=dms).status_code == 404
    assert ("exports", f"{case_id}/{export_id}.zip.enc") not in blobs.blobs
    statuses = client.get(f"/staff/cases/{case_id}/exports", headers=lawyer).json()["exports"]
    assert statuses[0]["status"] == "acknowledged"
    events = client.get(f"/staff/cases/{case_id}/audit", headers=lawyer).json()["events"]
    actions = [(e["source"], e["action"], e["outcome"]) for e in events]
    assert ("app", "export.released", "done") in actions
    assert ("vault", "open_export", "allowed") in actions
    assert ("app", "export.fetched", "done") in actions
    assert ("app", "export.acknowledged", "done") in actions


def test_export_api_refuses_wrong_tokens(
    client: TestClient, auth: Auth, reported: Invite, dev_auth: DevAuthenticator
) -> None:
    assert client.get("/export/v1/packages").status_code == 401
    user = _integration(dev_auth, app=False)
    assert client.get("/export/v1/packages", headers=user).status_code == 403
    no_role = _integration(dev_auth, ASSISTANT)
    assert client.get("/export/v1/packages", headers=no_role).status_code == 403
    assert client.get("/export/v1/packages", headers=auth("lawyer-1", LAWYER)).status_code == 403


def test_exports_expire(
    client: TestClient,
    auth: Auth,
    reported: Invite,
    services: Services,
    dev_auth: DevAuthenticator,
    clock: Clock,
) -> None:
    case_id = reported.case_id
    lawyer = auth("lawyer-1", LAWYER)
    report_id = _report_id(client, auth, case_id)
    export_id = client.post(
        f"/staff/cases/{case_id}/exports", json={"report_id": report_id}, headers=lawyer
    ).json()["id"]
    clock.advance(days=15)
    assert services.exports is not None
    assert services.exports.expire() == [export_id]
    dms = _integration(dev_auth)
    assert client.get("/export/v1/packages", headers=dms).json()["packages"] == []
    assert client.get(f"/export/v1/packages/{export_id}", headers=dms).status_code == 404


def test_export_requires_the_handling_lawyer(
    client: TestClient, auth: Auth, reported: Invite
) -> None:
    case_id = reported.case_id
    _assign_assistant(client, auth, case_id)
    report_id = _report_id(client, auth, case_id)
    r = client.post(
        f"/staff/cases/{case_id}/exports",
        json={"report_id": report_id},
        headers=auth("assistant-1", ASSISTANT),
    )
    assert r.status_code == 404


# ---- settings -----------------------------------------------------------------------------------


DEPLOYED: dict[str, object] = {
    "env": "prod",
    "llm_provider": "azure",
    "azure_openai_endpoint": "https://model.example.invalid",
    "azure_openai_chat_deployment": "chat",
    "receipt_key": "ab" * 32,
    "otp_key": "cd" * 32,
    "staff_auth": "entra",
    "entra_tenant_id": "11111111-2222-3333-4444-555555555555",
    "entra_api_audience": "api://casepal",
    "scanner": "defender",
    "notifier": "acs",
    "acs_endpoint": "https://acs.example.invalid",
    "acs_email_sender": "DoNotReply@kanzlei.example",
    "blob_account_url": "https://storage.example.invalid",
    "vault_scope": "api://casepal-vault/.default",
    "pseudonymizer_scope": "api://casepal-pseudonymizer/.default",
    "database_entra_auth": True,
}


def test_deployed_settings_require_entra() -> None:
    ok = ApiSettings(_env_file=None, **DEPLOYED)  # type: ignore[arg-type]
    assert ok.staff_auth == "entra"
    with pytest.raises(ValueError, match="Entra"):
        ApiSettings(_env_file=None, **{**DEPLOYED, "staff_auth": "dev"})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Entra"):
        ApiSettings(_env_file=None, **{**DEPLOYED, "entra_tenant_id": ""})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"scanner": "clamav"}, "Defender"),
        ({"notifier": "smtp"}, "Communication Services"),
        ({"acs_email_sender": ""}, "Communication Services"),
        ({"blob_account_url": ""}, "managed identity"),
        ({"blob_connection_string": "UseDevelopmentStorage=true"}, "managed identity"),
        ({"vault_scope": ""}, "managed identities"),
        ({"vault_token": "static-secret"}, "static service tokens"),
        ({"database_entra_auth": False}, "Entra authentication"),
        ({"ocr": "azure_di"}, "Document Intelligence"),
        ({"dev_auth_key": "ab" * 32}, "Entra"),
    ],
)
def test_deployed_settings_refuse_local_shortcuts(
    override: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        ApiSettings(_env_file=None, **{**DEPLOYED, **override})  # type: ignore[arg-type]
