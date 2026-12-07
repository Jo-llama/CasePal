"""In-memory reference index: BM25 + cosine similarity, fused with RRF."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from datetime import date

from casepal_legal.index.base import (
    CANDIDATES,
    Hit,
    SearchFilters,
    SearchRequest,
    check_vector,
    fuse,
)
from casepal_legal.model import IndexedChunk, in_force
from casepal_legal.text import tokens

_K1 = 1.2
_B = 0.75


def matches(chunk: IndexedChunk, filters: SearchFilters) -> bool:
    if filters.kinds and chunk.kind not in filters.kinds:
        return False
    if filters.sources and chunk.source not in filters.sources:
        return False
    if filters.areas and chunk.area not in filters.areas:
        return False
    if filters.law_keys and chunk.law_key not in filters.law_keys:
        return False
    if not in_force(chunk, filters.in_force_on):
        return False
    return not (
        filters.decided_from
        and chunk.kind == "decision"
        and (chunk.decision_date is None or chunk.decision_date < filters.decided_from)
    )


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class MemoryIndex:
    name = "memory"

    def __init__(self, dim: int | None = None) -> None:
        self._dim = dim
        self._chunks: dict[str, IndexedChunk] = {}
        self._terms: dict[str, Counter[str]] = {}

    async def ensure(self) -> None:
        return None

    async def chunk_hashes(self, doc_key: str) -> dict[str, str]:
        return {c.id: c.content_hash for c in self._chunks.values() if c.doc_key == doc_key}

    async def upsert(self, chunks: Sequence[IndexedChunk]) -> None:
        for chunk in chunks:
            check_vector(chunk.embedding, self._dim)
            self._chunks[chunk.id] = chunk
            self._terms[chunk.id] = Counter(
                tokens(f"{chunk.citation} {chunk.heading or ''} {chunk.text}")
            )

    async def delete(self, chunk_ids: Sequence[str]) -> None:
        for chunk_id in chunk_ids:
            self._chunks.pop(chunk_id, None)
            self._terms.pop(chunk_id, None)

    def _keyword(self, text: str, pool: list[IndexedChunk]) -> list[str]:
        query = set(tokens(text))
        if not query or not pool:
            return []
        lengths = {c.id: sum(self._terms[c.id].values()) for c in pool}
        avg = sum(lengths.values()) / len(lengths) or 1.0
        n = len(self._chunks)
        df = {t: sum(1 for terms in self._terms.values() if t in terms) for t in query}
        scored: list[tuple[float, str]] = []
        for chunk in pool:
            terms = self._terms[chunk.id]
            score = 0.0
            for term in query:
                tf = terms.get(term, 0)
                if not tf:
                    continue
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * tf * (_K1 + 1) / (tf + _K1 * (1 - _B + _B * lengths[chunk.id] / avg))
            if score > 0:
                scored.append((score, chunk.id))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [cid for _, cid in scored[:CANDIDATES]]

    def _vector(self, vector: Sequence[float] | None, pool: list[IndexedChunk]) -> list[str]:
        if vector is None:
            return []
        scored = [(_cosine(vector, c.embedding), c.id) for c in pool if c.embedding is not None]
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [cid for _, cid in scored[:CANDIDATES]]

    async def search(self, request: SearchRequest) -> list[Hit]:
        check_vector(request.vector, self._dim)
        pool = [c for c in self._chunks.values() if matches(c, request.filters)]
        fused = fuse(
            self._keyword(request.text, pool), self._vector(request.vector, pool), request.top_k
        )
        return [Hit(self._chunks[cid], score, kw, vec) for cid, score, kw, vec in fused]

    async def get(self, chunk_ids: Sequence[str]) -> list[IndexedChunk]:
        return [self._chunks[c] for c in chunk_ids if c in self._chunks]

    async def norm(
        self, law_key: str, section_key: str, *, on: date | None = None
    ) -> list[IndexedChunk]:
        found = [
            c
            for c in self._chunks.values()
            if c.law_key == law_key and c.section_key == section_key and in_force(c, on)
        ]
        return sorted(found, key=lambda c: c.locator)

    async def decisions(
        self, *, file_number_key: str | None = None, ecli: str | None = None
    ) -> list[IndexedChunk]:
        if not file_number_key and not ecli:
            return []
        found = [
            c
            for c in self._chunks.values()
            if c.kind == "decision"
            and (
                (file_number_key is not None and file_number_key in c.file_number_keys)
                or (
                    ecli is not None and c.ecli is not None and c.ecli.casefold() == ecli.casefold()
                )
            )
        ]
        return sorted(found, key=lambda c: (c.doc_key, c.locator))

    async def counts(self) -> dict[str, int]:
        return dict(Counter(c.source for c in self._chunks.values()))
