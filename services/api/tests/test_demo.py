"""The interview demo: a synthetic Kündigung case whose dates follow the demo day.

Synthetic data only. The planted legal issues must hold on any day the demo runs: the
Klagefrist is close but open, the Betriebsrat's week was not over, the stated notice date is too
early, and the severance offer expires before the Klagefrist.
"""

from __future__ import annotations

import json
import tomllib
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient

from casepal_api.auth import StaffRole
from casepal_api.demo.documents import generate
from casepal_api.demo.fallback import EXPORTS, save_report
from casepal_api.demo.handout import handout
from casepal_api.demo.seed import seed
from casepal_api.demo.timeline import de, timeline
from casepal_api.services import Services
from casepal_api.templates import TemplateRegistry
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_core.settings import Settings
from casepal_legal.catalogue import IssueCatalogue
from casepal_legal.citations import extract
from casepal_legal.deadlines import ReceiptInfo, klagefrist
from casepal_llm.factory import build_backend

from .conftest import Auth, H, Invite
from .test_analysis import _add_facts, _confirm

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "config" / "demo" / "kuendigung.toml"

DAYS = [
    date(2026, 12, 7),  # a Monday
    date(2027, 1, 3),  # a Sunday, just after New Year
    date(2027, 3, 1),  # the employment anniversary month
    date(2028, 2, 29),  # leap day
    date(2027, 8, 14),
    date(2026, 12, 21),  # the three weeks end on Christmas Day: moved past the holidays
    date(2027, 3, 22),  # ... on Good Friday: moved past Easter Monday
]


@pytest.mark.parametrize("today", DAYS, ids=str)
def test_the_planted_issues_hold_on_every_demo_day(today: date) -> None:
    t = timeline(today)
    deadline = klagefrist(ReceiptInfo(text=de(t.zugang)), None, today)
    assert deadline is not None
    assert deadline.urgent  # the warning shows in the staff panel (step 4 of docs/demo.md)
    assert 3 <= deadline.remaining_days <= 7
    assert t.offer_sent <= today < t.offer_deadline < deadline.end
    assert t.letter < t.zugang
    assert t.br_informed + timedelta(days=7) > t.letter  # § 102 Abs. 2 BetrVG week not over
    assert t.br_informed < t.letter
    assert t.br_informed.weekday() < 5  # an employer informs the works council on a workday
    assert t.letter.weekday() < 5
    assert t.notice_stated < t.notice_correct  # § 622 Abs. 2 Nr. 2 BGB: two months
    assert t.notice_correct.day == _last_day(t.notice_correct)
    assert t.years_of_service == 7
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


def test_documents_of_an_earlier_demo_day_are_removed(tmp_path: Path) -> None:
    # The dated names move with the demo day; a stale e-mail of the day before would otherwise
    # be uploaded next to the current one.
    generate(timeline(date(2026, 12, 7)), tmp_path)
    (tmp_path / "notes.txt").write_text("own file", encoding="utf-8")
    files = generate(timeline(date(2026, 12, 8)), tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        [f.name for f in files] + ["notes.txt"]
    )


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


# ---- offline mode: the mock model follows config/demo/kuendigung.toml ---------------------


@pytest.fixture
def mock_backend(prompts: PromptRegistry) -> Any:  # overrides the root fixture in this module
    # dim 8 like the test index (the stack uses 1536 for both)
    return build_backend(Settings(llm_mock_script=str(SCRIPT), embedding_dim=8), prompts)


def _script() -> dict[str, Any]:
    return tomllib.loads(SCRIPT.read_text(encoding="utf-8"))


def test_the_script_asks_every_template_point_in_order() -> None:
    template = TemplateRegistry().get("kuendigung")
    assert template is not None
    questions = _script()["questions"]
    asked = [k for q in questions for k in (q["key"], *q.get("also", ()))]
    assert asked == [f.key for f in template.facts]
    documents = {d.key for d in template.documents}
    requested = [q["document"] for q in questions if "document" in q]
    assert set(requested) == documents
    assert len(requested) == len(documents)


def test_each_scripted_assessment_cites_only_its_own_norms() -> None:
    """Every citation must be one the point of law brings as a source, so the check verifies it."""
    catalogue = IssueCatalogue.load(ROOT / "config" / "legal" / "issues" / "kuendigung.yaml")
    issues = {issue.title: issue for issue in catalogue.issues}
    for entry in _script()["assessments"]:
        issue = issues[entry["title"]]
        own = {(n.law, n.section) for n in issue.norms}
        text = "\n".join(str(v) for k, v in entry.items() if k != "title")
        citations = extract(text)
        assert all(c.kind == "norm" for c in citations), entry["title"]
        assert {(c.law, c.section) for c in citations} <= own, entry["title"]


def _events(client: TestClient, text: str) -> list[dict[str, Any]]:
    r = client.post("/intake/messages", json={"text": text}, headers=H)
    assert r.status_code == 200, r.text
    return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]


def _said(events: list[dict[str, Any]]) -> str:
    return "".join(e["text"] for e in events if e["type"] == "delta")


def test_the_scripted_interview_records_answers_and_computes_the_deadline(
    client: TestClient, session: Invite, auth: Auth
) -> None:
    t = timeline(date.today())
    questions = [q["ask"] for q in _script()["questions"]]
    first = _said(_events(client, "Hallo, ich habe die Kündigung bekommen. Was kann ich tun?"))
    assert questions[0] in first

    events = _events(client, f"Lag am {de(t.zugang)} abends im Briefkasten, normaler Brief.")
    assert questions[1] in _said(events)
    assert any(e["type"] == "document" for e in events)  # the letter, asked for with question 2

    lawyer = auth("lawyer-1", StaffRole.HANDLING_LAWYER)
    facts = client.get(f"/staff/cases/{session.case_id}/facts", headers=lawyer).json()
    assert "zugang_datum" in json.dumps(facts)
    deadlines = client.get(f"/staff/cases/{session.case_id}/deadlines", headers=lawyer).json()
    (found,) = deadlines["deadlines"]
    assert found["urgent"] is True

    events = _events(client, "Das weiß ich nicht.")
    assert questions[2] in _said(events)


def test_the_scripted_report_is_checked_like_a_real_one_and_can_be_kept(
    client: TestClient,
    session: Invite,
    services: Services,
    receipts: ReceiptKey,
    auth: Auth,
    tmp_path: Path,
) -> None:
    lawyer = auth("lawyer-1", StaffRole.HANDLING_LAWYER)
    assert save_report(client, lawyer, tmp_path) == []  # nothing confirmed yet
    _add_facts(services, receipts, session.case_id)
    _confirm(client)

    reports = client.get(f"/staff/cases/{session.case_id}/reports", headers=lawyer).json()
    report_id = reports["reports"][0]["id"]
    report = client.get(
        f"/staff/cases/{session.case_id}/reports/{report_id}", headers=lawyer
    ).json()["report"]
    scripted = {a["title"]: a for a in _script()["assessments"]}
    by_issue = {a["issue"]: a for a in report["wuerdigung"]}
    betriebsrat = by_issue["betriebsrat"]
    assert betriebsrat["status"] == "ok"
    assert betriebsrat["subsumtion"] == scripted["Anhörung des Betriebsrats"]["subsumtion"].strip()
    assert "Demo-Modus" in betriebsrat["offene_fragen"]  # never passed off as a model's work
    citations = {c["display"]: c["status"] for c in by_issue["klagefrist"]["citations"]}
    assert citations["§ 4 KSchG"] == "verified"  # checked against the index as usual

    saved = save_report(client, lawyer, tmp_path)
    assert [p.name for p in saved] == [name for _, _, name in EXPORTS]
    text = "".join(p.get_textpage().get_text_range() for p in pdfium.PdfDocument(saved[0]))
    assert "Anhörung des Betriebsrats" in text


class _FakeStaffApi:
    """Two cases, newest first: an offline (scripted) report, then one from the real model."""

    def __init__(self, models: dict[str, str]) -> None:
        self.models = models

    def get(self, path: str, params: Any = None, headers: Any = None) -> Any:
        class Response:
            def __init__(self, body: Any = None, content: bytes = b"") -> None:
                self._body, self.content = body, content

            def json(self) -> Any:
                return self._body

            def raise_for_status(self) -> None:
                return None

        parts = path.strip("/").split("/")
        if parts == ["staff", "cases"]:
            return Response({"cases": [{"id": case} for case in self.models]})
        case = parts[2]
        if parts[-1] == "reports":
            return Response({"reports": [{"id": f"r-{case}", "status": "ready"}]})
        if parts[-1].startswith("export."):
            return Response(content=self.models[case].encode())
        return Response({"report": {"meta": {"model": self.models[case]}}})


def test_the_kept_report_is_the_real_models_even_after_an_offline_try(tmp_path: Path) -> None:
    """D3 rehearsal: trying the offline mode after the rehearsal made its scripted report the
    newest, and save-report kept that one. A real model's report is preferred; a scripted one is
    kept only when there is no other."""
    both = _FakeStaffApi({"case-new": "mock-script", "case-old": "gpt-41"})
    saved = save_report(both, {}, tmp_path / "a")
    assert saved
    assert all(p.read_bytes() == b"gpt-41" for p in saved)
    only_scripted = _FakeStaffApi({"case-new": "mock-script"})
    saved = save_report(only_scripted, {}, tmp_path / "b")
    assert saved
    assert all(p.read_bytes() == b"mock-script" for p in saved)
