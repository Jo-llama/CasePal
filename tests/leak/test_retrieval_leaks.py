"""Leak suite (M6): case text → real pseudonymiser → Retriever → embedding + search backend.

Legal retrieval sends case-derived text to two places: the embedding model (via the LLM wrapper,
checked by the interceptor) and the search service (Azure AI Search when deployed, which keeps
query logs). Both must only ever see pseudonymised text. Target: 0 leaks in either.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from casepal_core.pii import Accepted, EntityType, RoleLabel
from casepal_core.sealed import ReceiptKey, VerifiedPseudonymisedText, restore
from casepal_legal.index.base import Hit, SearchRequest
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.retrieve import Retriever
from casepal_llm import LLMClient
from casepal_llm.interceptor import RecordingBackend, find_leaks
from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.detectors.azure_language import AzureReplayDetector
from casepal_pseudo.detectors.presidio_de import PresidioDetector
from casepal_pseudo.pipeline import Pseudonymiser
from casepal_vault.store import VaultStore

pytestmark = [pytest.mark.leak, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[2]
CORPUS = json.loads((REPO / "tests/leak/corpus/messages.json").read_text(encoding="utf-8"))
RECORDING = REPO / "services/pseudonymizer/recordings/azure_pii_corpus.json"


class RecordingIndex(MemoryIndex):
    """Stands in for the search service and records every query it receives."""

    def __init__(self) -> None:
        super().__init__(None)
        self.queries: list[str] = []

    async def search(self, request: SearchRequest) -> list[Hit]:
        self.queries.append(request.text)
        return await super().search(request)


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


@pytest.mark.parametrize("structured", [True, False], ids=["with_structured", "detectors_only"])
async def test_retrieval_queries_do_not_leak(
    structured: bool,
    presidio: PresidioDetector,
    vault_store: VaultStore,
    receipts: ReceiptKey,
    llm: LLMClient,
    recording: RecordingBackend,
) -> None:
    case_id = CORPUS["case_id"] + ("-rs" if structured else "-rd")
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
    index = RecordingIndex()
    retriever = Retriever(index, llm, receipts)

    searched = 0
    for item in CORPUS["messages"]:
        outcome = pseudo.pseudonymise(case_id, item["text"])
        if not isinstance(outcome, Accepted):
            continue  # fail closed: no retrieval at all
        sealed = restore("pseudonymised", outcome.text, outcome.scope, outcome.receipt)
        assert isinstance(sealed, VerifiedPseudonymisedText)
        await retriever.search(sealed)
        searched += 1

    planted = _planted()
    assert searched > 0
    assert len(index.queries) == searched
    recording.assert_no_leaks(planted)  # embedding inputs
    assert find_leaks((("search", q) for q in index.queries), planted) == []  # search service
