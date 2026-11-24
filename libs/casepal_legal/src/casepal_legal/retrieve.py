"""Retriever: the only way the rest of casepal queries the legal index.

* ``search`` takes a sealed query only: ``VerifiedPseudonymisedText`` (case content after the
  second scan) or ``PublicLegalText``. The query vector comes from the LLM wrapper, so the
  embedding call goes through the same boundary checks and leak interceptor as chat calls.
  Pseudonym tokens are removed from the keyword query; they carry no legal meaning.
* ``keyword`` is BM25 only, for public text typed by developers (CLI); nothing reaches a model.
* ``public_text`` seals a retrieved chunk as ``PublicLegalText`` for analysis prompts (M7).
"""

from __future__ import annotations

from casepal_core.sealed import PublicLegalText, ReceiptKey, VerifiedPseudonymisedText
from casepal_legal.index.base import Hit, SearchFilters, SearchIndex, SearchRequest
from casepal_legal.model import IndexedChunk
from casepal_legal.text import keyword_query
from casepal_llm import BoundaryViolation, LLMClient


class Retriever:
    def __init__(self, index: SearchIndex, llm: LLMClient, receipts: ReceiptKey) -> None:
        self._index = index
        self._llm = llm
        self._receipts = receipts

    @property
    def index(self) -> SearchIndex:
        return self._index

    async def search(
        self,
        query: VerifiedPseudonymisedText | PublicLegalText,
        *,
        filters: SearchFilters | None = None,
        top_k: int = 8,
    ) -> list[Hit]:
        if type(query) not in (VerifiedPseudonymisedText, PublicLegalText):
            raise BoundaryViolation("unsealed_content")
        if not self._receipts.verify(query):
            raise BoundaryViolation("invalid_receipt")
        if type(query) is PublicLegalText:
            vectors = await self._llm.embed([query])
        else:
            vectors = await self._llm.embed([query], case_id=query.scope)
        return await self._index.search(
            SearchRequest(
                text=keyword_query(query.text),
                vector=vectors[0],
                filters=filters or SearchFilters(),
                top_k=top_k,
            )
        )

    async def keyword(
        self, text: str, *, filters: SearchFilters | None = None, top_k: int = 8
    ) -> list[Hit]:
        return await self._index.search(
            SearchRequest(text=keyword_query(text), filters=filters or SearchFilters(), top_k=top_k)
        )

    def public_text(self, chunk: IndexedChunk) -> PublicLegalText:
        return self._receipts.seal_public_legal(f"{chunk.citation}\n{chunk.text}")
