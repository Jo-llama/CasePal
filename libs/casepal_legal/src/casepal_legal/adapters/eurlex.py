"""EUR-Lex / Cellar: stub for the MVP.

The adapter exists so the ingestion run, the index and reports already know the source. It yields
nothing and reports itself as unavailable; the report lists EU law as not covered (M7).
A real adapter would use the Cellar SPARQL endpoint for CELEX lookups and fetch the German
manifestation (e.g. Directive 2000/78/EC, Charter Art. 30).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from casepal_legal.model import LegalDocument, SourceId


class EurLexStubAdapter:
    source = SourceId.EURLEX

    @property
    def available(self) -> bool:
        return False

    @property
    def watermark(self) -> str | None:
        return None

    @property
    def failures(self) -> int:
        return 0

    async def documents(
        self, *, since: str | None = None, limit: int | None = None
    ) -> AsyncIterator[LegalDocument]:
        return
        yield  # pragma: no cover - makes this an async generator
