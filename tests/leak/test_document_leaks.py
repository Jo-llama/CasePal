"""Leak suite (M5): a synthetic letter with planted data through the real document pipeline
(scan → text layer → Presidio + de_core_news_lg + Azure replay → vault → redaction) and the agent's
cross-check. Checks: page texts, the redacted image and every model request. Target: 0 leaks."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.agent.agent import IntakeAgent
from casepal_api.agent.template_prompts import register_all
from casepal_api.db import Base as AppBase
from casepal_api.db import Case, SqlReviewQueue, StaffUser
from casepal_api.gate import IntakeGate
from casepal_api.templates import TemplateRegistry
from casepal_core.pii import Accepted, EntityType, FailClosed, RoleLabel
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_docs.extract import RENDER_DPI, load_pages
from casepal_docs.formats import DocKind
from casepal_docs.processor import DocumentProcessor
from casepal_docs.scanner import StubScanner
from casepal_llm import LLMClient
from casepal_llm.interceptor import RecordingBackend, find_leaks
from casepal_llm.testing import MockStep, ScriptedBackend, WireToolCall
from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.detectors.azure_language import AzureReplayDetector
from casepal_pseudo.pipeline import Pseudonymiser
from casepal_vault.store import VaultStore

pytestmark = [pytest.mark.leak, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[2]
CORPUS = json.loads((REPO / "tests/leak/corpus/messages.json").read_text(encoding="utf-8"))
RECORDING = REPO / "services/pseudonymizer/recordings/azure_pii_corpus.json"

LETTER_LINES = [
    "Quellwind Logistik Nord GmbH - www.quellwind-logistik.example",
    "Personalabteilung: personal@quellwind-logistik.example",
    "Frau Jolanthe Brückner-Hasselbach",
    "Fliederweg 17a, 21079 Hamburg",
    "Personalnummer: P-47110815",
    "Kündigung Ihres Arbeitsverhältnisses",
    "hiermit kündigen wir das mit Ihnen bestehende Arbeitsverhältnis ordentlich zum 31.01.2027.",
    "Rückfragen bitte an Frau Rieke Vandersee, rieke.vandersee@quellwind-logistik.example",
    "Ihr Gehalt wird bis dahin auf DE89 3704 0044 0532 0130 00 überwiesen.",
    "Hamburg, den 31.10.2026",
    "Detlef Ommerborn, Niederlassungsleitung",
    # The signature, as on the rehearsal's dismissal letter: NER missed it in context, and the
    # role mailbox above turned "Personal" into an e-mail token.
    "Mit freundlichen Grüßen",
    "Bramsiepe",
    "i. A. Hiltrud Bramsiepe",
    "Teamleiterin Personal",
]
# Words that must be blacked out on the image (each appears on the letter).
MUST_BE_BLACK = [
    "Quellwind",
    "Jolanthe",
    "Brückner-Hasselbach",
    "Fliederweg",
    "21079",
    "P-47110815",
    "Vandersee,",
    "rieke.vandersee@quellwind-logistik.example",
    "DE89",
    "Ommerborn,",
    "personal@quellwind-logistik.example",
    "Hiltrud",
    "Bramsiepe",
]
# Words that must stay readable on the image.
MUST_STAY = ["31.01.2027.", "Teamleiterin", "Personal"]


def make_pdf(lines: list[str]) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    for line in lines:
        pdf.cell(0, 9, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def planted_values() -> list[str]:
    out: list[str] = []
    for item in CORPUS["structured"]:
        if item["entity_type"] == "ADDRESS":
            out += ["Fliederweg 17a", "21079"]
        else:
            out.append(item["value"])
    return [*out, "rieke.vandersee@quellwind-logistik.example", "Hiltrud", "Bramsiepe"]


@dataclass
class AsyncAdapter:
    inner: Pseudonymiser

    async def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed:
        return await asyncio.to_thread(self.inner.pseudonymise, case_id, text)


def echo_responder(request: Any) -> MockStep:
    last = request.messages[-1]
    if last["role"] == "tool":
        return MockStep(text="Danke für das Schreiben.")
    content = str(last.get("content") or "")[-600:]
    return MockStep(
        tool_calls=(
            WireToolCall(
                f"c-{uuid.uuid4().hex[:6]}",
                "record_fact",
                json.dumps({"key": "sonstiges", "value": content, "certainty": "sicher"}),
            ),
        )
    )


def _dark(image: Any, box: tuple[int, int, int, int]) -> float:
    histogram = image.crop(box).convert("L").histogram()
    return sum(histogram[:40]) / sum(histogram)


@pytest.mark.parametrize(
    "structured", [True, False], ids=["with_structured_capture", "detectors_only"]
)
async def test_letter_does_not_leak(
    structured: bool,
    presidio: Any,
    vault_store: VaultStore,
    receipts: ReceiptKey,
    prompts: PromptRegistry,
    mock_backend: ScriptedBackend,
    recording: RecordingBackend,
    llm: LLMClient,
) -> None:
    case_id = f"case-leak-doc-{'s' if structured else 'd'}"
    if structured:
        for item in CORPUS["structured"]:
            role = RoleLabel(item["role"]) if item["role"] else None
            vault_store.register(case_id, EntityType(item["entity_type"]), item["value"], role)
    pseudo = Pseudonymiser(
        [presidio, AzureReplayDetector(RECORDING)], vault_store, receipts,
        load_keep_policy(), load_generalisation(),
    )  # fmt: skip
    letter = make_pdf(LETTER_LINES)
    result = await DocumentProcessor(
        StubScanner(), None, AsyncAdapter(pseudo).pseudonymise
    ).process(case_id, letter)
    assert result.status == "ready", (result.status, result.reason)
    (page,) = result.pages
    assert page.content is not None
    planted = planted_values()

    # 1. Page text: no planted value; legal facts kept.
    assert find_leaks([("page", page.content.text)], planted) == []
    for fact in ("31.01.2027", "31.10.2026", "ordentlich", "Hamburg", "Teamleiterin Personal"):
        assert fact in page.content.text, fact

    # 2. Redacted image: every planted word is black, and there is no text layer.
    assert result.redacted_pdf is not None
    redacted_pdf = pdfium.PdfDocument(result.redacted_pdf)
    assert redacted_pdf[0].get_textpage().count_chars() == 0
    redacted = redacted_pdf[0].render(scale=RENDER_DPI / 72).to_pil()
    (original,) = load_pages(letter, DocKind.PDF, ocr=None)
    for word in MUST_BE_BLACK:
        boxes = [w.box for w in original.words if w.text == word]
        assert boxes, f"{word!r} not found on the original"
        for box in boxes:
            assert _dark(redacted, box) > 0.9, f"{word!r} is not redacted"
    for word in MUST_STAY:
        box = next(w.box for w in original.words if w.text == word)
        assert _dark(redacted, box) < 0.5, f"{word!r} is redacted"

    # 3. The agent's cross-check: nothing planted reaches the model.
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    AppBase.metadata.create_all(engine)
    sessions: sessionmaker[Session] = sessionmaker(engine, expire_on_commit=False)
    with sessions.begin() as s:
        s.add(StaffUser(id="u1", entra_oid="lawyer-1"))
        s.add(
            Case(
                id=case_id,
                reference="2026/DOC",
                template_id="kuendigung",
                template_version=2,
                created_by="u1",
            )
        )
    templates = TemplateRegistry()
    register_all(prompts, templates)
    gate = IntakeGate(AsyncAdapter(pseudo), vault_store, SqlReviewQueue(sessions))
    agent = IntakeAgent(sessions, gate, llm, prompts, templates, vault_store)
    mock_backend.responder = echo_responder
    sealed = receipts.seal_pseudonymised(page.content.text, case_id)  # as restored from storage
    async for _ in agent.document_turn(
        case_id, "inv-1", "doc-1", "kuendigungsschreiben", [(1, sealed)]
    ):
        pass
    assert recording.request_count >= 2
    recording.assert_no_leaks(planted)
