"""SearchIndex: one interface, three backends (ADR-0009).

* ``MemoryIndex`` — reference implementation for unit tests.
* ``PgVectorIndex`` — local development: Postgres full text (``german``) + pgvector, RRF.
* ``AzureSearchIndex`` — production: Azure AI Search hybrid (BM25 + vectors, RRF in the service).

All three pass ``tests/test_index_contract.py``. Only ``casepal_legal`` constructs backends; the
rest of the system goes through ``Retriever`` (which accepts sealed queries only).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from casepal_legal.model import IndexedChunk


@dataclass(frozen=True, slots=True)
class SearchFilters:
    kinds: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    areas: tuple[str, ...] = ()
    law_keys: tuple[str, ...] = ()
    decided_from: date | None = None
    # Statute version in force on this date; None: the current version (ADR-0024).
    # Decisions have no versions and always pass.
    in_force_on: date | None = None


@dataclass(frozen=True, slots=True)
class SearchRequest:
    text: str
    vector: Sequence[float] | None = None
    filters: SearchFilters = field(default_factory=SearchFilters)
    top_k: int = 10


@dataclass(frozen=True, slots=True)
class Hit:
    chunk: IndexedChunk
    score: float
    keyword_rank: int | None = None  # 1-based; None if not in that list (or not reported)
    vector_rank: int | None = None


class SearchIndex(Protocol):
    name: str

    async def ensure(self) -> None:
        """Check (Postgres) or create (Azure, memory) the index structure."""
        ...

    async def chunk_hashes(self, doc_key: str) -> dict[str, str]:
        """chunk id → content hash for one source document (idempotent ingestion)."""
        ...

    async def upsert(self, chunks: Sequence[IndexedChunk]) -> None: ...

    async def delete(self, chunk_ids: Sequence[str]) -> None: ...

    async def search(self, request: SearchRequest) -> list[Hit]: ...

    async def get(self, chunk_ids: Sequence[str]) -> list[IndexedChunk]: ...

    # ---- lookups for citation verification (ADR-0011) ----------------------------------

    async def norm(
        self, law_key: str, section_key: str, *, on: date | None = None
    ) -> list[IndexedChunk]:
        """All chunks of a § / Artikel (every Absatz), e.g. ('kschg', '4'), in the version in
        force on ``on`` (default: the current one)."""
        ...

    async def decisions(
        self, *, file_number_key: str | None = None, ecli: str | None = None
    ) -> list[IndexedChunk]:
        """All chunks of the decision(s) with this Aktenzeichen or ECLI."""
        ...

    async def counts(self) -> dict[str, int]:
        """Chunks per source."""
        ...


RRF_K = 60
CANDIDATES = 50


def rrf(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion of several best-first id lists."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return scores


def fuse(
    keyword: Sequence[str], vector: Sequence[str], top_k: int
) -> list[tuple[str, float, int | None, int | None]]:
    scores = rrf([keyword, vector])
    kw = {cid: i for i, cid in enumerate(keyword, start=1)}
    vec = {cid: i for i, cid in enumerate(vector, start=1)}
    ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:top_k]
    return [(cid, score, kw.get(cid), vec.get(cid)) for cid, score in ordered]


def check_vector(vector: Sequence[float] | None, dim: int | None) -> None:
    if vector is not None and dim is not None and len(vector) != dim:
        raise ValueError("embedding dimension mismatch")
