"""M7: confirmation → analysis → report; access, export, deadlines, citations.

Synthetic data only.
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.analysis.render import blocks
from casepal_api.auth import StaffRole
from casepal_api.db import Fact
from casepal_api.services import Services
from casepal_core.sealed import ReceiptKey
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import chunk_from_json, chunk_id
from casepal_llm.interceptor import RecordingBackend
from casepal_llm.testing import MockStep, ScriptedBackend, WireToolCall, hashed_embedding

from .conftest import SNAPSHOT, Auth, Clock, H, Invite

PROMPTS = Path(__file__).resolve().parents[3] / "prompts" / "de"

LAWYER = StaffRole.HANDLING_LAWYER
ASSISTANT = StaffRole.ASSISTANT

FACTS = {
    "zugang_datum": ("03.11.2026, persönlich übergeben", "sicher"),
    "kuendigung_form": ("schriftlich, Original unterschrieben", "sicher"),
    "unterzeichner": ("[VORGESETZTER_1], Niederlassungsleitung, ohne Vollmacht", "sicher"),
    "kuendigungsart": ("ordentlich zum 31.01.2027", "sicher"),
    "beschaeftigt_seit": ("01.04.2014", "sicher"),
    "betriebsgroesse": ("200–499 Mitarbeiter", "vermutet"),
    "betriebsrat": ("Ja, es gibt einen Betriebsrat.", "sicher"),
    "gruende": ("Umstrukturierung, meine Stelle falle weg", "sicher"),
    "abmahnungen": ("Nein, keine.", "sicher"),
    "sonderkuendigungsschutz": ("Nein.", "sicher"),
    "vertragsart": ("unbefristet, Vollzeit", "sicher"),
    "bruttogehalt": ("3.450 €", "sicher"),
    "weitere_umstaende": ("Arbeitsort ist Hamburg.", "sicher"),
    "rechtsfrage_mandant": ("Habe ich Chancen, meinen Job zu behalten?", "sicher"),
}
REAL_NAMES = ["Detlef Ommerborn", "Jolanthe Brückner-Hasselbach", "Ommerborn"]


def _add_facts(
    services: Services,
    receipts: ReceiptKey,
    case_id: str,
    *,
    skip: tuple[str, ...] = (),
    **override: str,
) -> None:
    sessions: sessionmaker[Session] = services.sessions
    with sessions.begin() as s:
        for key, (value, certainty) in FACTS.items():
            if key in skip:
                continue
            value = override.get(key, value)
            sealed = receipts.seal_pseudonymised(value, case_id)
            s.add(
                Fact(
                    case_id=case_id,
                    key=key,
                    value=sealed.text,
                    value_provenance="pseudonymised",
                    value_receipt=sealed.receipt,
                    certainty=certainty,
                    source_kind="message",
                )
            )


def _confirm(client: TestClient) -> None:
    summary = client.get("/intake/summary", headers=H).json()
    r = client.post(
        "/intake/confirm", json={"fact_ids": summary["fact_ids"], "confirmed": True}, headers=H
    )
    assert r.status_code == 200, r.text


def _report(client: TestClient, auth: Auth, case_id: str, view: str = "pseudonymised") -> Any:
    lawyer = auth("lawyer-1", LAWYER)
    reports = client.get(f"/staff/cases/{case_id}/reports", headers=lawyer).json()["reports"]
    assert reports, reports
    assert reports[0]["status"] == "ready", reports
    r = client.get(
        f"/staff/cases/{case_id}/reports/{reports[0]['id']}", params={"view": view}, headers=lawyer
    )
    assert r.status_code == 200, r.text
    return reports[0]["id"], r.json()["report"]


@pytest.fixture
def reported(
    client: TestClient, session: Invite, services: Services, receipts: ReceiptKey
) -> Invite:
    _add_facts(services, receipts, session.case_id)
    _confirm(client)
    return session


def test_confirmation_produces_a_report(client: TestClient, auth: Auth, reported: Invite) -> None:
    _, report = _report(client, auth, reported.case_id)
    issues = [a["issue"] for a in report["wuerdigung"]]
    for key in ("klagefrist", "schriftform", "vollmacht", "betriebsrat", "betriebsbedingt"):
        assert key in issues
    assert "ausserordentlich" not in issues
    assert "befristung" not in issues
    assert report["meta"]["confirmed_by_client"] is True
    assert report["meta"]["facts_confirmed"] == len(FACTS)
    # mock model output is structured and its citations are checked against the index
    klagefrist = next(a for a in report["wuerdigung"] if a["issue"] == "klagefrist")
    assert klagefrist["status"] == "ok"
    assert "§ 4 KSchG – Anrufung des Arbeitsgerichts" in klagefrist["obersatz"]  # a real source
    assert klagefrist["obersatz"].startswith("[MOCK]")
    assert klagefrist["sources"][0]["label"].startswith("[Q1] § 4 KSchG")
    assert {c["display"]: c["status"] for c in klagefrist["citations"]}["§ 4 KSchG"] == "verified"
    assert any(s["citation"] == "§ 4 KSchG" and s["version_date"] for s in report["quellen"])
    assert report["nicht_abgedeckt"]
    assert "Landesrecht" in report["nicht_abgedeckt"][0]


def _statute_flags(report: Any, law: str) -> list[str | None]:
    return [
        s.get("fassung")
        for s in report["quellen"]
        if s["kind"] == "statute" and s["citation"].endswith(f" {law}")
    ]


def _fassung_gaps(report: Any) -> list[dict[str, str]]:
    return [g for g in report["luecken"] if g["kind"].startswith(("fassung_", "stichtag_"))]


def test_a_law_amended_shortly_before_the_stichtag_is_flagged(
    client: TestClient, auth: Auth, reported: Invite
) -> None:
    # The index holds today's version only. BGB: latest amending law of 23.07.2026, less than
    # 24 months before the Zugang (03.11.2026); it may have taken effect only afterwards.
    _, report = _report(client, auth, reported.case_id)
    assert report["stichtag"] == {"label": "Zugang der Kündigung", "date": "2026-11-03"}
    bgb = _statute_flags(report, "BGB")
    assert bgb
    assert set(bgb) == {"kurz_vor_stichtag"}
    kschg = _statute_flags(report, "KSchG")
    assert kschg
    assert set(kschg) == {None}  # last amended 2021
    gaps = _fassung_gaps(report)
    laws = [g["text"].split(":")[0] for g in gaps]
    assert len(laws) == len(set(laws))  # one gap per law, however many § were cited
    (bgb_gap,) = [g for g in gaps if g["text"].startswith("BGB:")]
    assert bgb_gap["kind"] == "fassung_kurz_vor_stichtag"
    assert "23.07.2026" in bgb_gap["text"]
    assert "03.11.2026" in bgb_gap["text"]
    assert "Inkrafttreten" in bgb_gap["text"]
    assert not [g for g in gaps if g["text"].startswith("KSchG:")]
    shown = [text for kind, text in blocks(report, "pseudonymised") if "§ 623 BGB" in text]
    assert any("Fassung zum Stichtag prüfen" in text for text in shown)


def test_a_law_amended_after_the_stichtag_is_flagged(
    client: TestClient, auth: Auth, session: Invite, services: Services, receipts: ReceiptKey
) -> None:
    _add_facts(services, receipts, session.case_id, zugang_datum="04.05.2026, per Post")
    _confirm(client)
    _, report = _report(client, auth, session.case_id)
    assert report["stichtag"]["date"] == "2026-05-04"
    assert set(_statute_flags(report, "BGB")) == {"nach_stichtag"}
    (bgb_gap,) = [g for g in _fassung_gaps(report) if g["text"].startswith("BGB:")]
    assert bgb_gap["kind"] == "fassung_nach_stichtag"
    assert "nach dem Stichtag" in bgb_gap["text"]


async def _keep_older_bgb(index: MemoryIndex) -> None:
    """The BGB as if the ingest had kept its previous version: Stand 01.12.2023, in force until
    the current Stand of 23.07.2026 (synthetic version history over the real snapshot texts)."""
    current = [
        chunk_from_json(c)
        for c in json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        if c["doc_key"] == "gii:bgb"
    ]
    changed = date(2026, 7, 23)
    assert {c.version_date for c in current} == {changed}
    old_key = "gii:bgb@2023-12-01"
    old = [
        replace(
            c,
            id=chunk_id(old_key, c.locator),
            doc_key=old_key,
            version_date=date(2023, 12, 1),
            valid_to=changed,
        )
        for c in current
    ]
    await index.upsert(
        [
            c.with_embedding(tuple(hashed_embedding(c.embedding_input, 8)))
            for c in [*old, *(replace(c, valid_from=changed) for c in current)]
        ]
    )


def test_the_version_in_force_on_the_stichtag_is_cited(
    client: TestClient,
    auth: Auth,
    session: Invite,
    services: Services,
    receipts: ReceiptKey,
    legal_index: MemoryIndex,
) -> None:
    asyncio.run(_keep_older_bgb(legal_index))
    _add_facts(services, receipts, session.case_id, zugang_datum="04.05.2026, per Post")
    _confirm(client)
    _, report = _report(client, auth, session.case_id)
    bgb = [s for s in report["quellen"] if s["kind"] == "statute" and s["law"] == "BGB"]
    assert bgb
    assert {(s["version_date"], s["valid_to"]) for s in bgb} == {("2023-12-01", "2026-07-23")}
    assert set(_statute_flags(report, "BGB")) == {None}  # Stand 2023: well before the Zugang
    assert not [g for g in _fassung_gaps(report) if g["text"].startswith("BGB:")]
    cited = [
        c
        for a in report["wuerdigung"]
        for c in a["citations"]
        if c["display"].endswith(" BGB") and c["status"] == "verified"
    ]
    assert cited
    assert {c["version_date"] for c in cited} == {"2023-12-01"}
    shown = [text for kind, text in blocks(report, "pseudonymised") if "§ 623 BGB" in text]
    assert any("Fassung bis 23.07.2026" in text for text in shown)


def test_without_a_stichtag_the_versions_are_reported_as_unchecked(
    client: TestClient, auth: Auth, session: Invite, services: Services, receipts: ReceiptKey
) -> None:
    _add_facts(services, receipts, session.case_id, skip=("zugang_datum",))
    _confirm(client)
    _, report = _report(client, auth, session.case_id)
    assert report["stichtag"] == {"label": "Zugang der Kündigung", "date": None}
    assert {s.get("fassung") for s in report["quellen"]} == {None}
    (gap,) = _fassung_gaps(report)
    assert gap["kind"] == "stichtag_unbekannt"
    assert "nicht geprüft" in gap["text"]


def test_tatbestand_is_chronological_and_separates_disputed(
    client: TestClient, auth: Auth, reported: Invite
) -> None:
    _, report = _report(client, auth, reported.case_id)
    t = report["tatbestand"]
    dated = [e["key"] for e in t["unstreitig"] if e["dates"]]
    labels = {e["key"]: e["label"] for e in t["unstreitig"]}
    assert labels["beschaeftigt_seit"] == "Beschäftigt seit"  # short report label
    assert dated[:3] == ["beschaeftigt_seit", "zugang_datum", "kuendigungsart"]
    disputed = {e["key"]: e["reasons"] for e in t["streitig"]}
    assert disputed["betriebsgroesse"] == ["nur vermutet"]
    assert "streitig" in disputed["gruende"][0]
    assert [e["key"] for e in t["fragen_mandant"]] == ["rechtsfrage_mandant"]


def test_a_documents_statements_are_listed_apart_and_reach_the_analysis_with_their_source(
    client: TestClient,
    auth: Auth,
    session: Invite,
    services: Services,
    receipts: ReceiptKey,
    recording: RecordingBackend,
) -> None:
    """D3 rehearsal: the letter says the works council was properly heard, the client says it was
    told days before and never answered. Both stand. Code cannot tell whether two wordings
    contradict (they almost never match word for word), so the Tatbestand lists the document's
    statements in their own section instead of marking every point disputed; the analysis sees
    which statement is the document's."""
    told = "Ja, erst drei Tage vorher informiert"
    _add_facts(services, receipts, session.case_id, betriebsrat=told)
    stated = "Laut Kündigungsschreiben: ordnungsgemäß angehört"
    sealed = receipts.seal_pseudonymised(stated, session.case_id)
    earlier = receipts.seal_pseudonymised("Laut Seite 1: Betriebsrat beteiligt", session.case_id)
    with services.sessions.begin() as s:
        current = Fact(
            case_id=session.case_id,
            key="betriebsrat",
            value=sealed.text,
            value_provenance="pseudonymised",
            value_receipt=sealed.receipt,
            certainty="sicher",
            source_kind="document",
            source_page=1,
        )
        s.add(current)
        s.flush()
        # the document's earlier reading, replaced by its later one: not the client changing
        # their account, so it does not make the client's fact disputed
        s.add(
            Fact(
                case_id=session.case_id,
                key="betriebsrat",
                value=earlier.text,
                value_provenance="pseudonymised",
                value_receipt=earlier.receipt,
                certainty="sicher",
                source_kind="document",
                source_page=1,
                superseded_by=current.id,
            )
        )
    _confirm(client)
    _, report = _report(client, auth, session.case_id)
    t = report["tatbestand"]
    (from_document,) = t["laut_unterlagen"]
    assert (from_document["key"], from_document["value"]) == ("betriebsrat", stated)
    assert from_document["source"] == "Unterlage (S. 1)"
    (clients,) = [e for e in t["unstreitig"] if e["key"] == "betriebsrat"]
    assert clients["value"] == told
    assert "betriebsrat" in {w["issue"] for w in report["wuerdigung"]}
    analysis = "\n".join(r.text for r in recording.records if "Anhörung des Betriebsrats" in r.text)
    assert f"betriebsrat | sicher | Unterlage | {stated}" in analysis
    assert f"betriebsrat | sicher | Person | {told}" in analysis
    text = "\n".join(str(b[1]) for b in blocks(report, "pseudonymised"))
    assert "Laut Unterlagen" in text
    assert stated in text


def test_deadline_is_computed_in_code(client: TestClient, auth: Auth, reported: Invite) -> None:
    _, report = _report(client, auth, reported.case_id)
    (deadline,) = report["fristen"]
    assert deadline["end"] == "2026-11-24"  # Tue 03.11. + 3 weeks; Hamburg detected, no holiday
    assert deadline["urgent"] is True
    assert deadline["remaining_days"] == 0
    assert "zu bestätigen" in deadline["note"]
    assert any("Klagefrist läuft in 0 Tag" in r["text"] for r in report["risiken"])
    assert any(r["basis"] == "§ 174 BGB" for r in report["risiken"])


def test_report_stays_pseudonymised_and_sources_naming_the_case_are_excluded(
    client: TestClient, auth: Auth, reported: Invite, recording: RecordingBackend
) -> None:
    _, report = _report(client, auth, reported.case_id)
    raw = json.dumps(report, ensure_ascii=False)
    assert "[VORGESETZTER_1]" in raw
    assert not any(name in raw for name in REAL_NAMES)
    assert any(g["kind"] == "sources_excluded" for g in report["luecken"])  # decision KARE…78
    recording.assert_no_leaks(REAL_NAMES)  # nothing of the case reached the model
    analysis = [r for r in recording.records if r.purpose == "analysis_issue"]
    assert len(analysis) == len(report["wuerdigung"])


def test_real_names_only_for_the_handling_lawyer(
    client: TestClient, auth: Auth, reported: Invite
) -> None:
    case_id = reported.case_id
    lawyer = auth("lawyer-1", LAWYER)
    assert (
        client.post(
            f"/staff/cases/{case_id}/assignments",
            json={"oid": "assistant-1", "role": "assistant"},
            headers=lawyer,
        ).status_code
        == 201
    )
    report_id, real = _report(client, auth, case_id, view="real")
    assert "Detlef Ommerborn" in json.dumps(real, ensure_ascii=False)
    assistant = auth("assistant-1", ASSISTANT)
    url = f"/staff/cases/{case_id}/reports/{report_id}"
    assert client.get(url, headers=assistant).status_code == 200
    assert client.get(url, params={"view": "real"}, headers=assistant).status_code == 404
    assert (
        client.get(f"{url}/export.pdf", params={"view": "real"}, headers=assistant).status_code
        == 404
    )
    stranger = auth("lawyer-2", LAWYER)
    assert client.get(url, headers=stranger).status_code == 404
    assert client.post(f"/staff/cases/{case_id}/reports", headers=assistant).status_code == 404
    assert client.get(url, params={"view": "x"}, headers=lawyer).status_code == 422


def _pdf_text(data: bytes) -> str:
    doc = pdfium.PdfDocument(data)
    return "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))


def test_exports(client: TestClient, auth: Auth, reported: Invite) -> None:
    lawyer = auth("lawyer-1", LAWYER)
    report_id, _ = _report(client, auth, reported.case_id)
    base = f"/staff/cases/{reported.case_id}/reports/{report_id}"
    pdf = client.get(f"{base}/export.pdf", headers=lawyer)
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    assert pdf.headers["cache-control"] == "no-store"
    text = _pdf_text(pdf.content)
    assert "Analysebericht" in text
    assert "Klagefrist" in text
    assert "[VORGESETZTER_1]" in text
    assert "Ommerborn" not in text
    real_pdf = _pdf_text(
        client.get(f"{base}/export.pdf", params={"view": "real"}, headers=lawyer).content
    )
    assert "Detlef Ommerborn" in real_pdf
    docx = client.get(f"{base}/export.docx", params={"view": "real"}, headers=lawyer)
    assert docx.status_code == 200
    with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
        xml = archive.read("word/document.xml").decode()
    assert "Rechtliche Würdigung" in xml
    assert "Detlef Ommerborn" in xml
    assert client.get(f"{base}/export.odt", headers=lawyer).status_code == 404


def test_fabricated_citations_are_flagged(
    client: TestClient,
    auth: Auth,
    session: Invite,
    services: Services,
    receipts: ReceiptKey,
    mock_backend: ScriptedBackend,
) -> None:
    args = {
        "obersatz": "Die Klage könnte nach § 4 S. 1 KSchG fristgerecht sein.",
        "voraussetzungen": "Vgl. § 999 BGB und BAG 9 AZR 111/11 sowie BAG 2 AZR 977/99.",
        "subsumtion": "„innerhalb von drei Wochen nach Zugang der schriftlichen Kündigung Klage“",
        "ergebnis": "Fristgerecht, wenn bis zum Fristende Klage erhoben wird.",
        "konfidenz": "hoch",
        "offene_fragen": "Zugangsnachweis.",
    }

    def responder(request: Any) -> MockStep:
        if request.purpose == "analysis_issue":
            call = WireToolCall(id="c1", name="gutachten", arguments=json.dumps(args))
            return MockStep(tool_calls=(call,))
        return MockStep(text="ok")

    mock_backend.responder = responder
    _add_facts(services, receipts, session.case_id)
    _confirm(client)
    _, report = _report(client, auth, session.case_id)
    klagefrist = next(a for a in report["wuerdigung"] if a["issue"] == "klagefrist")
    status = {c["display"]: (c["status"], c["reason"]) for c in klagefrist["citations"]}
    assert status["§ 4 KSchG"] == ("verified", "found")
    assert status["§ 999 BGB"] == ("unverified", "not_in_index")
    assert status["BAG, Urteil vom 12.03.2024 – 2 AZR 977/99"][0] == "verified"
    quote = next(c for c in klagefrist["citations"] if c["kind"] == "quote")
    assert quote["status"] == "verified"
    assert klagefrist["unverified"] == 1
    # the model said "hoch"; code caps it because of what the check found, and says why
    assert klagefrist["konfidenz_modell"] == "hoch"
    assert klagefrist["konfidenz"] == "mittel"
    assert "1 Zitat nicht verifiziert" in klagefrist["konfidenz_gruende"]
    assert "1 Entscheidung ohne Beleg entfernt" in klagefrist["konfidenz_gruende"]
    assert any(g["kind"] == "unverified_citations" for g in report["luecken"])

    # a decision not in the index came from the model's memory: out of the text, listed apart
    assert "9 AZR 111/11" not in status
    assert klagefrist["voraussetzungen"] == "Vgl. § 999 BGB sowie BAG 2 AZR 977/99."
    assert klagefrist["entscheidungen_ungeprueft"] == [
        {"display": "9 AZR 111/11", "raw": "BAG 9 AZR 111/11"}
    ]
    assert any(g["kind"] == "unchecked_decisions" for g in report["luecken"])

    # the source text sits with each citation and each [Q…] label, for the place it is cited
    by_display = {c["display"]: c for c in klagefrist["citations"]}
    assert "drei Wochen" in by_display["§ 4 KSchG"]["excerpt"]
    assert by_display["§ 999 BGB"]["excerpt"] is None
    assert quote["excerpt"]
    assert quote["highlight"]
    assert klagefrist["sources"]
    for s in klagefrist["sources"]:
        assert s["label"].startswith("[Q")
        assert s["excerpt"]
        assert s["citation"]
    # 2 AZR 977/99 also names a decision that mentions the case: its text never lands here
    assert not any(name in json.dumps(report, ensure_ascii=False) for name in REAL_NAMES)
    lawyer = auth("lawyer-1", LAWYER)
    report_id, _ = _report(client, auth, session.case_id)
    pdf = client.get(
        f"/staff/cases/{session.case_id}/reports/{report_id}/export.pdf", headers=lawyer
    )
    text = _pdf_text(pdf.content)
    assert "Vom Modell zusätzlich genannt" in text
    assert "Modell: hoch" in text
    assert "9 AZR 111/11" in text


def test_the_prompt_forbids_decisions_from_memory() -> None:
    system = (PROMPTS / "analysis_system.md").read_text(encoding="utf-8")
    assert "aus dem Gedächtnis" in system
    assert "entfernt" in system


def test_model_failure_marks_the_report_failed(
    client: TestClient,
    auth: Auth,
    session: Invite,
    services: Services,
    receipts: ReceiptKey,
    mock_backend: ScriptedBackend,
) -> None:
    def broken(request: Any) -> MockStep:
        raise TimeoutError

    mock_backend.responder = broken
    _add_facts(services, receipts, session.case_id)
    _confirm(client)  # the submission itself succeeds
    lawyer = auth("lawyer-1", LAWYER)
    reports = client.get(f"/staff/cases/{session.case_id}/reports", headers=lawyer).json()
    assert reports["reports"][0]["status"] == "failed"
    assert reports["reports"][0]["reason"] == "timeouterror"
    mock_backend.responder = None
    rerun = client.post(f"/staff/cases/{session.case_id}/reports", headers=lawyer)
    assert rerun.status_code == 202
    assert rerun.json()["status"] == "ready"


def test_urgent_alert_when_receipt_date_is_recorded(
    client: TestClient, auth: Auth, session: Invite, clock: Clock
) -> None:
    r = client.put(
        "/intake/summary/facts/zugang_datum",
        json={"value": "Ich habe sie am 10.11.2026 erhalten."},
        headers=H,
    )
    assert r.status_code == 200, r.text
    lawyer = auth("lawyer-1", LAWYER)
    alerts = client.get(f"/staff/cases/{session.case_id}/alerts", headers=lawyer).json()["alerts"]
    assert [(a["kind"], a["due_date"]) for a in alerts] == [("deadline_urgent", "2026-12-01")]
    deadlines = client.get(f"/staff/cases/{session.case_id}/deadlines", headers=lawyer).json()
    assert deadlines["deadlines"][0]["end"] == "2026-12-01"
    ack = client.post(
        f"/staff/cases/{session.case_id}/alerts/{alerts[0]['id']}/ack", headers=lawyer
    )
    assert ack.status_code == 200


def test_bundesland_changes_the_deadline(
    client: TestClient, auth: Auth, session: Invite, services: Services, receipts: ReceiptKey
) -> None:
    lawyer = auth("lawyer-1", LAWYER)
    case_id = session.case_id
    # Zugang Fri 10.10.2025 → Fri 31.10.2025: Reformationstag in Hamburg, not in Bavaria
    _add_facts(services, receipts, case_id, zugang_datum="10.10.2025")
    url = f"/staff/cases/{case_id}/deadlines"
    assert client.get(url, headers=lawyer).json()["deadlines"][0]["end"] == "2025-11-03"  # HH
    assert (
        client.put(
            f"/staff/cases/{case_id}/bundesland", json={"bundesland": "BY"}, headers=lawyer
        ).status_code
        == 200
    )
    assert client.get(url, headers=lawyer).json()["deadlines"][0]["end"] == "2025-10-31"
    bad = client.put(
        f"/staff/cases/{case_id}/bundesland", json={"bundesland": "XX"}, headers=lawyer
    )
    assert bad.status_code == 422
