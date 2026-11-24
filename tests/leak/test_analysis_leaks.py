"""Leak suite (M7): corpus → real pseudonymiser → facts → analysis engine → model + report.

The analysis puts case facts *and* public legal text into one prompt. Two leak paths are checked:
1. case data: only pseudonymised facts may reach the model;
2. public sources: a published decision that happens to name this case's employer and manager
   (planted below) must be excluded before sealing, otherwise it would re-link the pseudonyms.
The stored report (app database) must be pseudonymised, and the logs must hold nothing planted.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.agent.template_prompts import register_all
from casepal_api.analysis.wiring import wire_analysis
from casepal_api.db import Base, Case, Fact, Report, StaffUser
from casepal_api.templates import TemplateRegistry
from casepal_core.logging import configure_logging
from casepal_core.pii import Accepted, EntityType, RoleLabel
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import (
    ChunkDraft,
    Kind,
    LegalDocument,
    SourceId,
    build_chunks,
    chunk_from_json,
)
from casepal_llm import LLMClient
from casepal_llm.interceptor import RecordingBackend, find_leaks, log_content
from casepal_llm.testing import hashed_embedding
from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.detectors.azure_language import AzureReplayDetector
from casepal_pseudo.detectors.presidio_de import PresidioDetector
from casepal_pseudo.pipeline import Pseudonymiser
from casepal_vault.store import VaultStore

pytestmark = [pytest.mark.leak, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[2]
CORPUS = json.loads((REPO / "tests/leak/corpus/messages.json").read_text(encoding="utf-8"))
RECORDING = REPO / "services/pseudonymizer/recordings/azure_pii_corpus.json"
SNAPSHOT = REPO / "eval/legal_snapshot.json"


def _planted() -> list[str]:
    exclude = set(CORPUS["planted_exclude_words"])
    out: list[str] = []
    for item in CORPUS["structured"]:
        value: str = item["value"]
        if item["entity_type"] == "ADDRESS":
            for part in value.split(","):
                words = [w for w in part.split() if w not in exclude]
                if words:
                    out.append(" ".join(words))
        else:
            out.append(value)
    return out + list(CORPUS["planted_extra"])


def _planted_decision() -> LegalDocument:
    """A public decision that names the corpus employer and manager (synthetic)."""
    return LegalDocument(
        key="neuris:KARE900000099",
        source=SourceId.NEURIS,
        kind=Kind.DECISION,
        title="BAG, Urteil vom 01.02.2024 – 2 AZR 999/99",
        url="https://testphase.rechtsinformationen.bund.de/v1/rechtsprechung/KARE900000099.html",
        licence="Amtliches Werk (§ 5 UrhG)",
        court="BAG",
        file_numbers=("2 AZR 999/99",),
        decision_date=date(2024, 2, 1),
        chunks=(
            ChunkDraft(
                locator="tatbestand",
                citation="BAG, Urteil vom 01.02.2024 – 2 AZR 999/99",
                heading="Tatbestand",
                text="Die Quellwind Logistik Nord GmbH kündigte; Detlef Ommerborn unterschrieb "
                "die Kündigung. Die Klagefrist von drei Wochen nach Zugang wurde gewahrt.",
            ),
        ),
    )


async def _index() -> MemoryIndex:
    chunks = [chunk_from_json(c) for c in json.loads(SNAPSHOT.read_text(encoding="utf-8"))]
    chunks += build_chunks(_planted_decision())
    index = MemoryIndex()
    await index.upsert(
        [c.with_embedding(tuple(hashed_embedding(c.embedding_input, 8))) for c in chunks]
    )
    return index


@pytest.mark.parametrize("structured", [True, False], ids=["with_structured", "detectors_only"])
async def test_analysis_does_not_leak(
    structured: bool,
    presidio: PresidioDetector,
    vault_store: VaultStore,
    receipts: ReceiptKey,
    llm: LLMClient,
    recording: RecordingBackend,
    prompts: PromptRegistry,
) -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    case_id = CORPUS["case_id"] + ("-as" if structured else "-ad")
    if structured:
        for item in CORPUS["structured"]:
            role = RoleLabel(item["role"]) if item["role"] else None
            vault_store.register(case_id, EntityType(item["entity_type"]), item["value"], role)
    pseudo = Pseudonymiser(
        [presidio, AzureReplayDetector(RECORDING)],
        vault_store,
        receipts,
        load_keep_policy(),
        load_generalisation(),
    )
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions.begin() as s:
        s.add(StaffUser(id="u1", entra_oid="lawyer-oid"))
        s.add(Case(id=case_id, reference="2026/LEAK", template_id="kuendigung",
                   template_version=2, created_by="u1"))  # fmt: skip
        # every admitted corpus message becomes a fact, as the agent would record it
        for i, item in enumerate(CORPUS["messages"]):
            outcome = pseudo.pseudonymise(case_id, item["text"])
            if not isinstance(outcome, Accepted):
                continue  # fail closed: never recorded, never analysed
            key = "zugang_datum" if i == 0 else ("gruende" if i == 1 else "sonstiges")
            s.add(
                Fact(
                    case_id=case_id,
                    key=key,
                    value=outcome.text,
                    value_provenance="pseudonymised",
                    value_receipt=outcome.receipt,
                    certainty="sicher",
                    source_kind="message",
                )
            )
    templates = TemplateRegistry()
    register_all(prompts, templates)
    analysis = wire_analysis(
        sessions,
        llm,
        prompts,
        templates,
        receipts,
        await _index(),
        vault_store,
        clock=lambda: datetime(2026, 11, 24, 9, 0, tzinfo=UTC),
    )
    report_id = analysis.create(case_id, "staff")
    assert await analysis.run(report_id) == "ready"

    planted = _planted()
    recording.assert_no_leaks(planted)  # model requests
    with sessions() as s:
        report = s.get(Report, report_id)
        assert report is not None
        assert report.content is not None
        content = report.content
    stored = json.dumps(content, ensure_ascii=False)
    assert find_leaks([("report", stored)], planted) == []  # app database
    assert find_leaks([("logs", log_content(stream.getvalue()))], planted) == []
    analysis_requests = [r for r in recording.records if r.purpose == "analysis_issue"]
    assert len(analysis_requests) == len(content["wuerdigung"]) > 0
    if structured:  # employer and manager are in the dictionary → the decision is excluded
        assert any(g["kind"] == "sources_excluded" for g in content["luecken"])
        assert "KARE900000099" not in stored
