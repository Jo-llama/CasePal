"""The interview demo: a synthetic Kündigung case whose dates follow the demo day.

Synthetic data only. The planted legal issues must hold on any day the demo runs: the
Klagefrist is close but open, the Betriebsrat's week was not over, the stated notice date is too
early, and the severance offer expires before the Klagefrist.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient

from casepal_api.auth import StaffRole
from casepal_api.demo.documents import generate
from casepal_api.demo.handout import handout
from casepal_api.demo.seed import seed
from casepal_api.demo.timeline import de, timeline

from .conftest import Auth

DAYS = [
    date(2026, 12, 7),  # a Monday
    date(2027, 1, 3),  # a Sunday, just after New Year
    date(2027, 3, 1),  # the employment anniversary month
    date(2028, 2, 29),  # leap day
    date(2027, 8, 14),
]


@pytest.mark.parametrize("today", DAYS, ids=str)
def test_the_planted_issues_hold_on_every_demo_day(today: date) -> None:
    t = timeline(today)
    klagefrist = t.zugang + timedelta(days=21)  # § 4 KSchG, before § 193 BGB adjustments
    assert 7 <= (klagefrist - today).days <= 14  # urgent, not missed
    assert t.letter < t.zugang
    assert t.br_informed + timedelta(days=7) > t.letter  # § 102 Abs. 2 BetrVG week not over
    assert t.notice_stated < t.notice_correct  # § 622 Abs. 2 Nr. 2 BGB: two months
    assert t.notice_correct.day == _last_day(t.notice_correct)
    assert t.years_of_service == 7
    assert t.offer_sent <= today < t.offer_deadline < klagefrist
    assert t.release_from <= t.notice_stated
    assert t.severance == 12_705  # 0.5 × 7 × (3,450 € + 180 €)
    assert (t.zugang - t.abmahnung).days > 180
    assert t.abmahnung.weekday() < 5
    assert t.start.day == 1
    assert t.start < t.promotion < t.abmahnung


def _last_day(day: date) -> int:
    return ((day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).day


def test_the_documents_carry_the_timeline(tmp_path: Path) -> None:
    t = timeline(date(2027, 8, 14))
    files = generate(t, tmp_path)
    assert [f.name for f in files] == [
        "01_Kuendigungsschreiben_Foto.jpg",
        "02_Arbeitsvertrag_mit_Nachtrag_Scan.pdf",
        f"03_Abmahnung_{t.abmahnung.isoformat()}.pdf",
        "04_Gehaltsabrechnungen.pdf",
        f"05_Email_Aufhebungsangebot_{t.offer_sent.isoformat()}.pdf",
    ]
    text = "".join(page.get_textpage().get_text_range() for page in pdfium.PdfDocument(files[4]))
    assert de(t.offer_deadline) in text
    assert de(t.letter) in text
    assert "12.705,00" in text


def test_the_handout_gives_the_client_lines_with_the_dates() -> None:
    t = timeline(date(2026, 12, 7))
    text = handout(t)
    assert de(t.zugang) in text
    assert de(t.offer_deadline) in text
    assert de(t.notice_stated) in text
    assert "Klagefrist" in text  # what the report must show, for the presenter


def test_seed_creates_the_case_and_the_invitation(client: TestClient, auth: Auth) -> None:
    lawyer = auth("demo-lawyer", StaffRole.HANDLING_LAWYER)
    result = seed(client, lawyer, timeline(date(2026, 12, 7)))
    assert "/i#" in result.link
    case = client.get(f"/staff/cases/{result.case_id}", headers=lawyer).json()
    roles = {(p["entity_type"], p["role"]) for p in case["participants"]}
    assert ("PERSON", "MANDANT") in roles
    assert ("EMAIL", "MANDANT") in roles
    assert ("ORGANISATION", "ARBEITGEBER") in roles
    assert len(case["invitations"]) == 1
    assert case["invitations"][0]["channel"] == "email"
