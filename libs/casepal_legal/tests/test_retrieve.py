from __future__ import annotations

from collections.abc import Sequence

import pytest
from fakes import GII, KSCHG_XML

from casepal_core.sealed import PublicLegalText, ReceiptKey, VerifiedPseudonymisedText
from casepal_legal.adapters.gii import parse_gii
from casepal_legal.config import GiiLaw
from casepal_legal.index.base import Hit, SearchRequest
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import build_chunks
from casepal_legal.retrieve import Retriever
from casepal_llm import BoundaryViolation, LLMClient
from casepal_llm.interceptor import RecordingBackend

CASE = "case-synthetic-legal-1"


class SpyIndex(MemoryIndex):
    def __init__(self) -> None:
        super().__init__(8)
        self.requests: list[SearchRequest] = []

    async def search(self, request: SearchRequest) -> list[Hit]:
        self.requests.append(request)
        return await super().search(request)


@pytest.fixture
async def spy(llm: LLMClient, receipts: ReceiptKey) -> SpyIndex:
    index = SpyIndex()
    chunks = build_chunks(parse_gii(KSCHG_XML.encode(), GiiLaw("kschg"), GII))
    sealed = [receipts.seal_public_legal(c.embedding_input) for c in chunks]
    vectors: Sequence[Sequence[float]] = await llm.embed(sealed)
    await index.upsert([c.with_embedding(tuple(v)) for c, v in zip(chunks, vectors, strict=True)])
    return index


async def test_pseudonymised_query_is_embedded_in_case_scope(
    spy: SpyIndex, llm: LLMClient, receipts: ReceiptKey, recording: RecordingBackend
) -> None:
    retriever = Retriever(spy, llm, receipts)
    before = recording.request_count
    query = receipts.seal_pseudonymised(
        "[PERSON_1] hat die Kündigung von [ARBEITGEBER_1] am 3. November erhalten. "
        "Klage binnen drei Wochen?",
        CASE,
    )
    hits = await retriever.search(query)
    assert "§ 4 KSchG" in [h.chunk.citation for h in hits if h.keyword_rank == 1]
    assert recording.request_count == before + 1
    sent = spy.requests[-1]
    assert "[PERSON_1]" not in sent.text
    assert "[ARBEITGEBER_1]" not in sent.text
    assert "drei Wochen" in sent.text
    assert sent.vector is not None


async def test_public_query(spy: SpyIndex, llm: LLMClient, receipts: ReceiptKey) -> None:
    retriever = Retriever(spy, llm, receipts)
    hits = await retriever.search(receipts.seal_public_legal("Geltungsbereich Kleinbetrieb"))
    assert any(h.chunk.section == "§ 23" for h in hits)


async def test_unsealed_or_forged_queries_are_refused(
    spy: SpyIndex, llm: LLMClient, receipts: ReceiptKey, recording: RecordingBackend
) -> None:
    retriever = Retriever(spy, llm, receipts)
    before = recording.request_count
    with pytest.raises(BoundaryViolation):
        await retriever.search("Jolanthe Brückner-Hasselbach Kündigung")  # type: ignore[arg-type]
    with pytest.raises(BoundaryViolation):
        await retriever.search(VerifiedPseudonymisedText("Kündigung", CASE, "0" * 64))
    with pytest.raises(BoundaryViolation):
        await retriever.search(ReceiptKey(b"x" * 32).seal_public_legal("Kündigung"))
    assert recording.request_count == before  # nothing reached the model
    assert spy.requests == []  # nor the index


async def test_keyword_search_never_calls_the_model(
    spy: SpyIndex, llm: LLMClient, receipts: ReceiptKey, recording: RecordingBackend
) -> None:
    before = recording.request_count
    hits = await Retriever(spy, llm, receipts).keyword("drei Wochen Klage")
    assert hits[0].chunk.citation == "§ 4 KSchG"
    assert recording.request_count == before
    assert spy.requests[-1].vector is None


async def test_chunks_are_sealed_as_public_legal_text(
    spy: SpyIndex, llm: LLMClient, receipts: ReceiptKey
) -> None:
    chunk = (await spy.norm("kschg", "4"))[0]
    sealed = Retriever(spy, llm, receipts).public_text(chunk)
    assert type(sealed) is PublicLegalText
    assert receipts.verify(sealed)
    assert sealed.text.startswith("§ 4 KSchG\n")
