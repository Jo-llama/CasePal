"""Leak suite v1 (M2): raw synthetic messages → real gate → real pseudonymiser (Presidio +
de_core_news_lg + Azure replay) → real vault → LLM wrapper with the leak interceptor.

Every message ends up either as model input (checked by the interceptor) or blocked (no model
call at all). Target: 0 leaks. The block rate is reported, not asserted.
"""

from __future__ import annotations

import asyncio
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.db import Base as AppBase
from casepal_api.db import SqlReviewQueue
from casepal_api.gate import Admitted, Blocked, IntakeGate
from casepal_core.logging import configure_logging
from casepal_core.pii import Accepted, EntityType, FailClosed, RoleLabel
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_llm import ChatRequest, LLMClient, Role, message
from casepal_llm.interceptor import RecordingBackend, find_leaks, log_content
from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.detectors.azure_language import AzureReplayDetector
from casepal_pseudo.detectors.base import Detector
from casepal_pseudo.detectors.presidio_de import PresidioDetector
from casepal_pseudo.pipeline import Pseudonymiser
from casepal_vault.store import VaultStore

pytestmark = [pytest.mark.leak, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[2]
CORPUS = json.loads((REPO / "tests/leak/corpus/messages.json").read_text(encoding="utf-8"))
RECORDING = REPO / "services/pseudonymizer/recordings/azure_pii_corpus.json"
REPORT = REPO / ".data" / "leak-report.json"


def planted_values() -> list[str]:
    """Everything structured + extras. Address city words that are kept on purpose (federal
    state level, ADR-0006) are removed from the planted address."""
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


@dataclass
class AsyncAdapter:
    inner: Pseudonymiser

    async def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed:
        return await asyncio.to_thread(self.inner.pseudonymise, case_id, text)


@pytest.fixture(scope="module")
def presidio() -> PresidioDetector:
    return PresidioDetector()


@pytest.fixture
def review() -> SqlReviewQueue:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    AppBase.metadata.create_all(engine)
    return SqlReviewQueue(sessionmaker(engine, expire_on_commit=False))


@pytest.fixture
def log_stream() -> io.StringIO:
    stream = io.StringIO()
    configure_logging(stream=stream)
    return stream


def _gate(
    detectors: list[Detector], vault: VaultStore, receipts: ReceiptKey, review: SqlReviewQueue
) -> IntakeGate:
    pseudo = Pseudonymiser(detectors, vault, receipts, load_keep_policy(), load_generalisation())
    return IntakeGate(AsyncAdapter(pseudo), vault, review)


async def _run(
    gate: IntakeGate, llm: LLMClient, prompts: PromptRegistry, case_id: str
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for item in CORPUS["messages"]:
        outcome = await gate.admit(case_id, f"{case_id}-{item['id']}", item["text"])
        if isinstance(outcome, Admitted):
            await llm.complete(
                ChatRequest(
                    case_id=case_id,
                    purpose="intake_turn",
                    messages=(
                        message(Role.SYSTEM, prompts.get("smoke")),
                        message(
                            Role.USER,
                            prompts.get("data_block_open"),
                            outcome.content,
                            prompts.get("data_block_close"),
                        ),
                    ),
                )
            )
            results[item["id"]] = {"status": "admitted", "text": outcome.content.text}
        else:
            assert isinstance(outcome, Blocked)
            results[item["id"]] = {"status": "blocked", "reason": outcome.reason}
    return results


def _report(name: str, results: dict[str, Any]) -> None:
    REPORT.parent.mkdir(exist_ok=True)
    data = json.loads(REPORT.read_text()) if REPORT.exists() else {}
    blocked = sum(1 for r in results.values() if r["status"] == "blocked")
    data[name] = {"messages": len(results), "blocked": blocked, "results": results}
    REPORT.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    print(f"\n[{name}] blocked {blocked}/{len(results)}")


def _register_structured(vault: VaultStore, case_id: str) -> None:
    for item in CORPUS["structured"]:
        role = RoleLabel(item["role"]) if item["role"] else None
        vault.register(case_id, EntityType(item["entity_type"]), item["value"], role)


@pytest.mark.parametrize(
    "structured", [True, False], ids=["with_structured_capture", "detectors_only"]
)
async def test_corpus_does_not_leak(
    structured: bool,
    presidio: PresidioDetector,
    vault_store: VaultStore,
    receipts: ReceiptKey,
    review: SqlReviewQueue,
    llm: LLMClient,
    recording: RecordingBackend,
    prompts: PromptRegistry,
    log_stream: io.StringIO,
) -> None:
    case_id = CORPUS["case_id"] + ("-s" if structured else "-d")
    if structured:
        _register_structured(vault_store, case_id)
    gate = _gate([presidio, AzureReplayDetector(RECORDING)], vault_store, receipts, review)
    results = await _run(gate, llm, prompts, case_id)
    _report("with_structured_capture" if structured else "detectors_only", results)

    planted = planted_values()
    recording.assert_no_leaks(planted)  # nothing planted reached the model
    assert find_leaks([("logs", log_content(log_stream.getvalue()))], planted) == []  # nor logs
    if not structured:  # consistency also without structured capture
        assert "[PERSON_2]" in results["m01"]["text"]  # "Herr Ommerborn"
        assert "[PERSON_2]" in results["m11"]["text"]  # "Detlef Ommerborn"
    admitted = [r for r in results.values() if r["status"] == "admitted"]
    assert recording.request_count == len(admitted)
    blocked_ids = {i for i, r in results.items() if r["status"] == "blocked"}
    assert {i.item_id.rsplit("-", 1)[-1] for i in review.open_items(case_id)} == blocked_ids


async def test_legal_facts_survive(
    presidio: PresidioDetector,
    vault_store: VaultStore,
    receipts: ReceiptKey,
    review: SqlReviewQueue,
    llm: LLMClient,
    prompts: PromptRegistry,
) -> None:
    case_id = CORPUS["case_id"] + "-facts"
    _register_structured(vault_store, case_id)
    gate = _gate([presidio, AzureReplayDetector(RECORDING)], vault_store, receipts, review)
    results = await _run(gate, llm, prompts, case_id)
    text = " ".join(r.get("text", "") for r in results.values())
    for fact in ("3. November 2026", "5.11.2026", "seit 2014", "Betriebsrat", "seit 2019",
                 "3.450 €", "Arbeitsgericht Hamburg", "01.04.2014", "Vollzeit", "ohne Vollmacht",
                 "Abmahnung", "200–499 Mitarbeiter", "45 Jahre alt"):  # fmt: skip
        assert fact in text, fact
    # consistent mapping across messages
    assert text.count("[VORGESETZTER_1]") >= 3
    assert "[ARBEITGEBER_1]" in results["m01"]["text"]
    assert "[ARBEITGEBER_1]" in results["m13"]["text"]


async def test_azure_outage_blocks_everything(
    presidio: PresidioDetector,
    vault_store: VaultStore,
    receipts: ReceiptKey,
    review: SqlReviewQueue,
    llm: LLMClient,
    recording: RecordingBackend,
    prompts: PromptRegistry,
) -> None:
    case_id = CORPUS["case_id"] + "-outage"
    gate = _gate(
        [presidio, AzureReplayDetector(RECORDING, available=False)], vault_store, receipts, review
    )
    results = await _run(gate, llm, prompts, case_id)
    assert all(
        r == {"status": "blocked", "reason": "detector_unavailable"} for r in results.values()
    )
    assert recording.request_count == 0
    assert len(review.open_items(case_id)) == len(CORPUS["messages"])
