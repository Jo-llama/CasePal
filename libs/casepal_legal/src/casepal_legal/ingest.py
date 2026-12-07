"""Idempotent ingestion: source document → chunks → (only changed) embeddings → index.

* A chunk's id is derived from (document key, locator); its content hash covers text and
  metadata. Unchanged chunks are neither re-embedded nor re-written; chunks that disappeared
  from the source document are deleted.
* The watermark is stored only after a complete run. A failing source (after retries) ends its
  run with status ``source_unavailable``; the previous watermark stays, the next run repeats.
* A run that stops at the document cap stores the adapter's resume cursor (``Resumable``) so the
  next run goes on instead of starting over; a manual run with ``limit`` leaves the cursor alone.
* The same decision can come from more than one source (an OLDP copy of a BAG decision). Decisions
  are matched by ECLI; the source earlier in SOURCE_PRECEDENCE keeps it: a lower-ranked copy
  is skipped (and removed if it was indexed before), a higher-ranked one replaces earlier copies.
  Decisions without an ECLI are not matched.
* A statute whose Stand moves forward keeps its previous version (ADR-0024): the old chunks are
  copied to ``<key>@<old Stand>`` with ``valid_to`` = the new Stand, and the new chunks start
  there (``valid_from``). The first version stored stays open towards the past. A text change
  under the same Stand (a correction) or a Stand that moves backwards replaces in place.
* Embedding inputs are public legal text, sealed as ``PublicLegalText`` (scope ``public``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import Engine, text

from casepal_core.logging import get_logger
from casepal_core.sealed import ReceiptKey
from casepal_legal.adapters.base import Adapter, Resumable
from casepal_legal.http import SourceUnavailable
from casepal_legal.index.base import SearchIndex
from casepal_legal.model import (
    IndexedChunk,
    Kind,
    LegalDocument,
    SourceId,
    archive_key,
    build_chunks,
    chunk_id,
    content_hash,
)
from casepal_llm import LLMClient

_log = get_logger("legal.ingest")

# Which source keeps a decision that several sources publish: the official one first.
SOURCE_PRECEDENCE: tuple[SourceId, ...] = (SourceId.NEURIS, SourceId.OLDP)


def _rank(source: str) -> int:
    ranks = [s.value for s in SOURCE_PRECEDENCE]
    return ranks.index(source) if source in ranks else len(ranks)


def _rehashed(chunk: IndexedChunk) -> IndexedChunk:
    return replace(chunk, content_hash=content_hash(chunk))


class LegalEmbedder:
    """Embeds chunk texts through the LLM wrapper as public legal text."""

    def __init__(self, llm: LLMClient, receipts: ReceiptKey, batch: int = 32) -> None:
        self._llm = llm
        self._receipts = receipts
        self._batch = batch
        self.calls = 0

    async def embed(self, chunks: Sequence[IndexedChunk]) -> list[IndexedChunk]:
        out: list[IndexedChunk] = []
        for i in range(0, len(chunks), self._batch):
            batch = chunks[i : i + self._batch]
            sealed = [self._receipts.seal_public_legal(c.embedding_input) for c in batch]
            vectors = await self._llm.embed(sealed)
            self.calls += 1
            out.extend(
                c.with_embedding(tuple(float(x) for x in v))
                for c, v in zip(batch, vectors, strict=True)
            )
        return out


@dataclass
class IngestStats:
    source: str
    status: str = "ok"  # ok | partial | not_available | source_unavailable
    documents: int = 0
    unchanged_documents: int = 0
    chunks_written: int = 0
    chunks_embedded: int = 0
    chunks_deleted: int = 0
    failed_documents: int = 0
    duplicate_documents: int = 0  # kept from a higher-ranked source instead
    chunks_archived: int = 0  # superseded statute versions kept (ADR-0024)
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class SourceState:
    source: str
    watermark: str | None
    last_status: str
    last_run_at: datetime
    last_stats: dict[str, object] = field(default_factory=dict)
    resume: str | None = None  # where a capped run goes on (Resumable adapters)


class StateStore(Protocol):
    async def get(self, source: str) -> SourceState | None: ...

    async def save(self, state: SourceState) -> None: ...


class MemoryStateStore:
    def __init__(self) -> None:
        self.states: dict[str, SourceState] = {}

    async def get(self, source: str) -> SourceState | None:
        return self.states.get(source)

    async def save(self, state: SourceState) -> None:
        self.states[state.source] = state


class PgStateStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def get(self, source: str) -> SourceState | None:
        def query() -> SourceState | None:
            with self._engine.begin() as conn:
                row = conn.execute(
                    text(
                        "SELECT source, watermark, last_status, last_run_at, last_stats, resume "
                        "FROM legal.source_state WHERE source = :s"
                    ),
                    {"s": source},
                ).first()
            if row is None:
                return None
            stats = row.last_stats if isinstance(row.last_stats, dict) else {}
            return SourceState(
                row.source, row.watermark, row.last_status, row.last_run_at, stats, row.resume
            )

        return await asyncio.to_thread(query)

    async def save(self, state: SourceState) -> None:
        def write() -> None:
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO legal.source_state "
                        "(source, watermark, last_status, last_run_at, last_stats, resume) "
                        "VALUES (:s, :w, :st, :at, CAST(:stats AS jsonb), :r) "
                        "ON CONFLICT (source) DO UPDATE SET watermark = EXCLUDED.watermark, "
                        "last_status = EXCLUDED.last_status, last_run_at = EXCLUDED.last_run_at, "
                        "last_stats = EXCLUDED.last_stats, resume = EXCLUDED.resume"
                    ),
                    {
                        "s": state.source,
                        "w": state.watermark,
                        "st": state.last_status,
                        "at": state.last_run_at,
                        "stats": json.dumps(state.last_stats),
                        "r": state.resume,
                    },
                )

        await asyncio.to_thread(write)


class Ingestor:
    def __init__(
        self,
        index: SearchIndex,
        embedder: LegalEmbedder,
        state: StateStore,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._index = index
        self._embedder = embedder
        self._state = state
        self._clock = clock

    async def run(self, adapter: Adapter, *, limit: int | None = None) -> IngestStats:
        source = adapter.source.value
        stats = IngestStats(source=source)
        started = self._clock()
        previous = await self._state.get(source)
        resume = previous.resume if previous else None
        if not adapter.available:
            stats.status = "not_available"
            await self._finish(stats, previous.watermark if previous else None, started, resume)
            return stats
        since = previous.watermark if previous else None
        if isinstance(adapter, Resumable):
            adapter.resume_from(resume)
        try:
            async for doc in adapter.documents(since=since, limit=limit):
                await self._apply(doc, stats)
        except SourceUnavailable as exc:
            stats.status = "source_unavailable"
            _log.error("legal.ingest.source_unavailable", source=source, reason=exc.reason)
            await self._finish(stats, since, started, resume)
            return stats
        stats.failed_documents = adapter.failures
        complete = getattr(adapter, "complete", True) and limit is None
        if not complete:
            stats.status = "partial"
        watermark = adapter.watermark if complete and adapter.watermark else since
        if limit is None and isinstance(adapter, Resumable):
            resume = None if complete else adapter.resume_cursor
        await self._finish(stats, watermark, started, resume)
        return stats

    async def _apply(self, doc: LegalDocument, stats: IngestStats) -> None:
        stats.documents += 1
        existing = await self._index.chunk_hashes(doc.key)
        chunks = build_chunks(doc)
        replaced: list[str] = []
        duplicate = False
        if doc.kind is Kind.DECISION and doc.ecli:
            copies = [c for c in await self._index.decisions(ecli=doc.ecli) if c.doc_key != doc.key]
            own = _rank(doc.source.value)
            if any(_rank(c.source) < own for c in copies):
                duplicate = True
                stats.duplicate_documents += 1
                chunks = []  # a better source has it; drop any copy indexed before
            else:
                replaced = [c.id for c in copies if _rank(c.source) > own]
        if doc.kind is Kind.STATUTE and existing:
            chunks = await self._keep_previous_version(doc, chunks, list(existing), stats)
        changed = [c for c in chunks if existing.get(c.id) != c.content_hash]
        stale = sorted((set(existing) - {c.id for c in chunks}) | set(replaced))
        if not changed and not stale:
            if not duplicate:
                stats.unchanged_documents += 1
            return
        if changed:
            embedded = await self._embedder.embed(changed)
            await self._index.upsert(embedded)
            stats.chunks_written += len(embedded)
            stats.chunks_embedded += len(embedded)
        if stale:
            await self._index.delete(stale)
            stats.chunks_deleted += len(stale)

    async def _keep_previous_version(
        self,
        doc: LegalDocument,
        chunks: list[IndexedChunk],
        existing: list[str],
        stats: IngestStats,
    ) -> list[IndexedChunk]:
        """Archive the stored version if the Stand moved forward; date the new chunks."""
        stored = await self._index.get(sorted(existing))
        dated = next((c for c in stored if c.version_date is not None), None)
        if dated is None or dated.version_date is None:
            return chunks
        since = dated.valid_from
        if doc.version_date is not None and doc.version_date > dated.version_date:
            key = archive_key(doc.key, dated.version_date)
            archived = [
                _rehashed(
                    replace(
                        c,
                        id=chunk_id(key, c.locator),
                        doc_key=key,
                        valid_to=doc.version_date,
                        embedding=None,
                    )
                )
                for c in stored
            ]
            embedded = await self._embedder.embed(archived)
            await self._index.upsert(embedded)
            stats.chunks_archived += len(embedded)
            stats.chunks_embedded += len(embedded)
            since = doc.version_date
        return [_rehashed(replace(c, valid_from=since)) for c in chunks]

    async def _finish(
        self, stats: IngestStats, watermark: str | None, started: datetime, resume: str | None
    ) -> None:
        stats.duration_ms = round((self._clock() - started).total_seconds() * 1000)
        await self._state.save(
            SourceState(
                source=stats.source,
                watermark=watermark,
                last_status=stats.status,
                last_run_at=self._clock(),
                last_stats={k: v for k, v in asdict(stats).items() if k != "source"},
                resume=resume,
            )
        )
        _log.info(
            "legal.ingest.finished",
            source=stats.source,
            status=stats.status,
            count=stats.documents,
            chunks_written=stats.chunks_written,
            chunks_deleted=stats.chunks_deleted,
            failed=stats.failed_documents,
            duration_ms=stats.duration_ms,
        )
