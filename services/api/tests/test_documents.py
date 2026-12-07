"""Documents (brief §2): upload, encryption, processing, fail-closed, cross-check, access."""

from __future__ import annotations

import json
from typing import Any

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from casepal_api.auth import StaffRole
from casepal_api.db import DocumentPage, DocumentRequest, Fact, ReviewItem
from casepal_core.sealed import ReceiptKey, VerifiedPseudonymisedText
from casepal_docs.blobstore import InMemoryBlobStore
from casepal_docs.scanner import EICAR
from casepal_llm.interceptor import RecordingBackend
from casepal_llm.testing import MockStep, ScriptedBackend, WireToolCall
from casepal_vault.policy import InMemoryAuditSink

from .conftest import Auth, H, Invite

LAWYER = StaffRole.HANDLING_LAWYER


def make_pdf(lines: list[str]) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    for line in lines:
        pdf.cell(0, 10, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


LETTER = make_pdf(
    [
        "Kündigung Ihres Arbeitsverhältnisses",
        "hiermit kündigen wir das Arbeitsverhältnis ordentlich zum 31.01.2027.",
        "Hamburg, den 31.10.2026",
        "Detlef Ommerborn, Niederlassungsleitung",
    ]
)


def _upload(client: TestClient, data: bytes, key: str | None = "kuendigungsschreiben") -> Any:
    form = {"checklist_key": key} if key else {}
    return client.post(
        "/intake/documents",
        files={"file": ("brief.pdf", data, "application/pdf")},
        data=form,
        headers=H,
    )


def test_upload_processes_and_stores_only_pseudonymised_pages(
    client: TestClient, session: Invite, app_engine: Engine, blobs: InMemoryBlobStore,
    receipts: ReceiptKey,
) -> None:  # fmt: skip
    r = _upload(client, LETTER)
    assert r.status_code == 202, r.text
    doc = r.json()
    assert (doc["status"], doc["label"]) == (
        "ready",
        "Kündigungsschreiben (Vorder- und Rückseite, ggf. Umschlag)",
    )

    with sessionmaker(app_engine)() as s:
        (page,) = s.scalars(select(DocumentPage)).all()
    assert page.text is not None
    assert page.receipt is not None
    assert "[VORGESETZTER_1]" in page.text
    assert "Ommerborn" not in page.text
    assert receipts.verify(VerifiedPseudonymisedText(page.text, session.case_id, page.receipt))

    original = blobs.blobs[("originals", f"{session.case_id}/{doc['id']}")]
    assert b"%PDF" not in original  # stored encrypted
    assert b"Ommerborn" not in original
    redacted = blobs.blobs[("redacted", f"{session.case_id}/{doc['id']}.pdf")]
    assert pdfium.PdfDocument(redacted)[0].get_textpage().count_chars() == 0


def test_rejects_unsupported_and_oversized(
    client: TestClient,
    session: Invite,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _upload(client, b"MZ not a pdf").status_code == 415
    assert _upload(client, LETTER, key="passwoerter").status_code == 422
    import casepal_api.documents as documents
    import casepal_api.routes.intake as intake

    monkeypatch.setattr(documents, "MAX_BYTES", 100)
    monkeypatch.setattr(intake, "MAX_BYTES", 100)
    assert _upload(client, LETTER).status_code == 413


def test_malware_is_discarded(
    client: TestClient,
    session: Invite,
    blobs: InMemoryBlobStore,
) -> None:
    doc = _upload(client, LETTER + b"\n%" + EICAR).json()
    assert (doc["status"], doc["reason"]) == ("infected", "malware")
    assert ("originals", f"{session.case_id}/{doc['id']}") not in blobs.blobs


def test_page_that_fails_closed_goes_to_review(
    client: TestClient,
    session: Invite,
    app_engine: Engine,
    recording: RecordingBackend,
) -> None:
    doc = _upload(client, make_pdf(["Dieses Schreiben enthält UNSICHER markierte Inhalte."])).json()
    assert (doc["status"], doc["reason"]) == ("blocked_review", "residual_pii")
    with sessionmaker(app_engine)() as s:
        (item,) = s.scalars(select(ReviewItem)).all()
        assert s.scalars(select(DocumentPage)).all() == []
    assert (item.item_type, item.item_id) == ("document", doc["id"])
    assert client.post(f"/intake/documents/{doc['id']}/check", headers=H).status_code == 409
    assert recording.request_count == 0


def test_cross_check_records_facts_with_document_source(
    client: TestClient, session: Invite, app_engine: Engine,
    mock_backend: ScriptedBackend, recording: RecordingBackend,
) -> None:  # fmt: skip
    doc = _upload(client, LETTER).json()
    call = WireToolCall(
        "c1",
        "record_fact",
        json.dumps(
            {"key": "zugang_datum", "value": "Schreiben datiert 31.10.2026", "certainty": "sicher"}
        ),
    )
    mock_backend._queue.extend(
        [
            MockStep(tool_calls=(call,)),
            MockStep(text=""),
            MockStep(
                text="Danke für das Schreiben von [VORGESETZTER_1]. Wann haben Sie es erhalten?"
            ),
        ]
    )
    r = client.post(f"/intake/documents/{doc['id']}/check", headers=H)
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    text = "".join(e["text"] for e in events if e["type"] == "delta")
    assert text == "Danke für das Schreiben von Detlef Ommerborn. Wann haben Sie es erhalten?"

    page_request = recording.records[0].text
    assert "[VORGESETZTER_1], Niederlassungsleitung" in page_request
    assert "Ommerborn" not in page_request
    with sessionmaker(app_engine)() as s:
        fact = s.scalars(select(Fact)).one()
        request = s.scalars(select(DocumentRequest)).all()
    assert (fact.source_kind, fact.source_document_id, fact.source_page) == (
        "document",
        doc["id"],
        1,
    )
    assert request == []  # uploaded without a prior request: nothing to mark
    assert client.post(f"/intake/documents/{doc['id']}/check", headers=H).status_code == 409


def _check(client: TestClient, document_id: str) -> str:
    r = client.post(f"/intake/documents/{document_id}/check", headers=H)
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    return "".join(e["text"] for e in events if e["type"] == "delta")


def test_a_document_does_not_overwrite_the_clients_account(
    client: TestClient, session: Invite, app_engine: Engine,
    mock_backend: ScriptedBackend, recording: RecordingBackend,
) -> None:  # fmt: skip
    """D3 rehearsal: the letter's "Betriebsrat ordnungsgemäß angehört" replaced the client's own
    account. A document's statement is recorded beside it, with its source, and both stay."""
    fact = WireToolCall(
        "m1",
        "record_fact",
        json.dumps(
            {"key": "betriebsrat", "value": "Ja, erst am 13.11. informiert", "certainty": "sicher"}
        ),
    )
    mock_backend._queue.extend([MockStep(tool_calls=(fact,)), MockStep(text="Danke.")])
    client.post(
        "/intake/messages", json={"text": "Betriebsrat erst am 13.11. informiert."}, headers=H
    )

    doc = _upload(client, LETTER).json()
    claims = [
        WireToolCall(
            f"d{i}",
            "record_fact",
            json.dumps({"key": "betriebsrat", "value": value, "certainty": "sicher"}),
        )
        for i, value in enumerate(
            [
                "Laut Kündigungsschreiben: angehört",
                "Laut Kündigungsschreiben: ordnungsgemäß angehört",
            ]
        )
    ]
    mock_backend._queue.extend(
        [
            MockStep(tool_calls=(claims[0],)),
            MockStep(tool_calls=(claims[1],)),  # read again: the later reading replaces its own
            MockStep(text=""),
            MockStep(text="Das Schreiben sagt, der Betriebsrat wurde angehört. Stimmt das?"),
        ]
    )
    _check(client, doc["id"])
    with sessionmaker(app_engine)() as s:
        current = s.scalars(
            select(Fact).where(Fact.key == "betriebsrat", Fact.superseded_by.is_(None))
        ).all()
    assert sorted((f.source_kind, f.value) for f in current) == [
        ("document", "Laut Kündigungsschreiben: ordnungsgemäß angehört"),
        ("message", "Ja, erst am 13.11. informiert"),
    ]
    # the model sees both, each with its source
    state = recording.records[-1].text
    assert "betriebsrat | sicher | Person | Ja, erst am 13.11. informiert" in state
    assert "betriebsrat | sicher | Unterlage | Laut Kündigungsschreiben" in state

    # the client's summary shows the document's statement as such
    summary = client.get("/intake/summary", headers=H).json()
    item = next(i for i in summary["items"] if i["key"] == "betriebsrat")
    assert sorted(f["from_document"] for f in item["facts"]) == [False, True]


def test_a_point_only_a_document_answers_is_still_asked(
    client: TestClient, session: Invite, app_engine: Engine,
    mock_backend: ScriptedBackend, recording: RecordingBackend,
) -> None:  # fmt: skip
    doc = _upload(client, LETTER).json()
    claim = WireToolCall(
        "d1",
        "record_fact",
        json.dumps(
            {"key": "betriebsrat", "value": "Laut Schreiben: angehört", "certainty": "sicher"}
        ),
    )
    mock_backend._queue.extend(
        [MockStep(tool_calls=(claim,)), MockStep(text=""), MockStep(text="Danke.")]
    )
    _check(client, doc["id"])
    open_points = recording.records[-1].text.split("Noch offene Pflichtpunkte", 1)[1]
    assert "betriebsrat" in open_points.split("Angeforderte", 1)[0]


def test_only_the_handling_lawyer_opens_originals(
    client: TestClient,
    session: Invite,
    auth: Auth,
    audit_sink: InMemoryAuditSink,
) -> None:
    doc = _upload(client, LETTER).json()
    base = f"/staff/cases/{session.case_id}/documents/{doc['id']}"
    lawyer = auth("lawyer-1", LAWYER)
    r = client.get(f"{base}/original", headers=lawyer)
    assert r.status_code == 200
    assert r.content == LETTER
    assert (
        client.get(f"{base}/redacted", headers=lawyer).headers["content-type"] == "application/pdf"
    )

    client.post(
        f"/staff/cases/{session.case_id}/assignments",
        json={"oid": "assistant-1", "role": "assistant"},
        headers=lawyer,
    )
    assistant = auth("assistant-1", StaffRole.ASSISTANT)
    assert client.get(f"{base}/original", headers=assistant).status_code == 404
    assert client.get(f"{base}/redacted", headers=assistant).status_code == 200
    listed = client.get(f"/staff/cases/{session.case_id}/documents", headers=assistant).json()
    assert listed["documents"][0]["status"] == "ready"

    opened = [e for e in audit_sink.events if e.action == "open_original"]
    assert [(e.actor_kind, e.outcome) for e in opened] == [
        ("document_pipeline", "allowed"),
        ("handling_lawyer", "allowed"),
    ]


PAYSLIP = make_pdf(
    ["Entgeltabrechnung Oktober 2026", "Personalnummer 40817", "Gesamtbrutto 3.630,00 EUR"]
)


def test_a_dropped_document_is_named_and_filed_by_its_content(
    client: TestClient, session: Invite, app_engine: Engine, auth: Auth
) -> None:
    # Several files dropped at once arrive without a checklist item: the type found in the
    # pseudonymised text names the document and files it under the matching item.
    letter = _upload(client, LETTER, key=None).json()
    payslip = _upload(client, PAYSLIP, key=None).json()
    assert (letter["type_label"], letter["checklist_key"]) == (
        "Kündigungsschreiben",
        "kuendigungsschreiben",
    )
    assert (payslip["type_label"], payslip["checklist_key"]) == (
        "Gehaltsabrechnung",
        "gehaltsabrechnungen",
    )
    with sessionmaker(app_engine)() as s:
        requests = {r.checklist_key: r.status for r in s.scalars(select(DocumentRequest))}
    assert requests.get("kuendigungsschreiben", "uploaded") == "uploaded"

    listed = client.get("/intake/documents", headers=H).json()["documents"]
    assert [d["type_label"] for d in listed] == ["Kündigungsschreiben", "Gehaltsabrechnung"]
    staff = client.get(
        f"/staff/cases/{session.case_id}/documents", headers=auth("lawyer-1", LAWYER)
    ).json()["documents"]
    assert [d["type_label"] for d in staff] == ["Kündigungsschreiben", "Gehaltsabrechnung"]


def test_the_clients_choice_of_item_stands_and_an_unknown_document_stays_generic(
    client: TestClient, session: Invite
) -> None:
    # Uploaded under "Arbeitsvertrag" although it is a payslip: the client's item stands,
    # the name says what it is.
    doc = _upload(client, PAYSLIP, key="arbeitsvertrag").json()
    assert (doc["type_label"], doc["checklist_key"]) == ("Gehaltsabrechnung", "arbeitsvertrag")
    other = _upload(client, make_pdf(["Rezept: Mehl, Zucker, Eier."]), key=None).json()
    assert (other["type_label"], other["checklist_key"]) == (None, None)


async def test_procrastinate_runner_defers_a_job() -> None:
    from procrastinate.testing import InMemoryConnector

    from casepal_api.jobs import ProcrastinateRunner, app
    from casepal_api.settings import ApiSettings

    connector = InMemoryConnector()
    with app.replace_connector(connector):
        runner = ProcrastinateRunner(ApiSettings(_env_file=None))  # type: ignore[call-arg]
        runner._schema_checked = True  # the in-memory connector has no SQL schema
        await runner.enqueue("doc-1")
    (job,) = connector.jobs.values()
    assert (job["task_name"], job["args"], job["queue_name"]) == (
        "process_document",
        {"document_id": "doc-1"},
        "documents",
    )
