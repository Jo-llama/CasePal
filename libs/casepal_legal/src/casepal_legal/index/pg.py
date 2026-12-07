"""Postgres backend: ``german`` full-text search + pgvector cosine distance, fused with RRF.

The tables live in the ``legal`` schema of the app database (public data only). The schema is
created by the api's Alembic migrations ``0005_legal_index`` (``schema_v1_statements``) and
``0009_legal_resume`` (``schema_v2_statements``); a change to the schema needs a new function
and a new migration, never an edit of an existing one. ``0010_legal_versions``
(``schema_v3_statements``) adds the validity range of statute versions (ADR-0024).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any, TypeVar

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from casepal_legal.index.base import (
    CANDIDATES,
    Hit,
    SearchFilters,
    SearchRequest,
    check_vector,
    fuse,
)
from casepal_legal.model import DATE_FIELDS, IndexedChunk

T = TypeVar("T")

COLUMNS = [
    "id",
    "doc_key",
    "source",
    "kind",
    "title",
    "citation",
    "locator",
    "text",
    "url",
    "licence",
    "area",
    "content_hash",
    "heading",
    "law",
    "law_key",
    "section",
    "section_key",
    "paragraph",
    "eli",
    "ecli",
    "court",
    "decision_type",
    "file_numbers",
    "file_number_keys",
    "norms",
    "decision_date",
    "version_date",
    "version_note",
    "attribution",
    "valid_from",
    "valid_to",
]


def schema_v1_statements(dim: int) -> list[str]:
    if not 1 <= dim <= 2000:  # pgvector HNSW limit
        raise ValueError("embedding dimension must be between 1 and 2000")
    return [
        "CREATE EXTENSION IF NOT EXISTS vector",
        "CREATE SCHEMA IF NOT EXISTS legal",
        f"""
        CREATE TABLE legal.chunks (
            id text PRIMARY KEY,
            doc_key text NOT NULL,
            source text NOT NULL,
            kind text NOT NULL,
            title text NOT NULL,
            citation text NOT NULL,
            locator text NOT NULL,
            text text NOT NULL,
            url text NOT NULL,
            licence text NOT NULL,
            area text NOT NULL,
            content_hash text NOT NULL,
            heading text,
            law text,
            law_key text,
            section text,
            section_key text,
            paragraph text,
            eli text,
            ecli text,
            court text,
            decision_type text,
            file_numbers text[] NOT NULL DEFAULT '{{}}',
            file_number_keys text[] NOT NULL DEFAULT '{{}}',
            norms text[] NOT NULL DEFAULT '{{}}',
            decision_date date,
            version_date date,
            version_note text,
            attribution text,
            embedding vector({dim}),
            updated_at timestamptz NOT NULL DEFAULT now(),
            tsv tsvector GENERATED ALWAYS AS (
                setweight(to_tsvector('german', citation || ' ' || coalesce(heading, '')), 'A')
                || setweight(to_tsvector('german', text), 'B')
            ) STORED
        )
        """,
        "CREATE INDEX ix_legal_chunks_doc ON legal.chunks (doc_key)",
        "CREATE INDEX ix_legal_chunks_norm ON legal.chunks (law_key, section_key)",
        "CREATE INDEX ix_legal_chunks_ecli ON legal.chunks (lower(ecli))",
        "CREATE INDEX ix_legal_chunks_files ON legal.chunks USING gin (file_number_keys)",
        "CREATE INDEX ix_legal_chunks_tsv ON legal.chunks USING gin (tsv)",
        "CREATE INDEX ix_legal_chunks_vec ON legal.chunks USING hnsw (embedding vector_cosine_ops)",
        """
        CREATE TABLE legal.source_state (
            source text PRIMARY KEY,
            watermark text,
            last_run_at timestamptz,
            last_status text,
            last_stats jsonb
        )
        """,
    ]


SCHEMA_V1_DROP = ["DROP TABLE IF EXISTS legal.source_state", "DROP TABLE IF EXISTS legal.chunks"]


def schema_v2_statements() -> list[str]:
    """v2 (migration ``0009_legal_resume``): where a capped ingestion run goes on."""
    return ["ALTER TABLE legal.source_state ADD COLUMN resume text"]


SCHEMA_V2_DROP = ["ALTER TABLE legal.source_state DROP COLUMN IF EXISTS resume"]


def schema_v3_statements() -> list[str]:
    """v3 (migration ``0010_legal_versions``): validity range of statute versions."""
    return [
        "ALTER TABLE legal.chunks ADD COLUMN valid_from date, ADD COLUMN valid_to date",
        "CREATE INDEX ix_legal_chunks_current ON legal.chunks (law_key, section_key) "
        "WHERE valid_to IS NULL",
    ]


SCHEMA_V3_DROP = [
    "DROP INDEX IF EXISTS legal.ix_legal_chunks_current",
    "DELETE FROM legal.chunks WHERE valid_to IS NOT NULL",  # superseded versions
    "ALTER TABLE legal.chunks DROP COLUMN IF EXISTS valid_from, DROP COLUMN IF EXISTS valid_to",
]


def _in_force_sql(on: date | None, params: dict[str, Any]) -> str:
    if on is None:
        return "valid_to IS NULL"
    params["f_on"] = on
    return "(valid_from IS NULL OR valid_from <= :f_on) AND (valid_to IS NULL OR valid_to > :f_on)"


_WORD = re.compile(r"\w{2,}", re.UNICODE)


def tsquery_any(query: str, limit: int = 64) -> str | None:
    """OR-query of the words (to_tsquery syntax). Words are \\w only, so quoting is safe."""
    words: list[str] = []
    for word in _WORD.findall(query.casefold()):
        if word not in words:
            words.append(word)
    return " | ".join(f"'{w}'" for w in words[:limit]) or None


def _vector_literal(vector: Sequence[float] | None) -> str | None:
    return None if vector is None else "[" + ",".join(f"{float(x):.7g}" for x in vector) + "]"


def _filters_sql(filters: SearchFilters, params: dict[str, Any]) -> str:
    clauses: list[str] = []
    for column, values in (
        ("kind", filters.kinds),
        ("source", filters.sources),
        ("area", filters.areas),
        ("law_key", filters.law_keys),
    ):
        if values:
            params[f"f_{column}"] = list(values)
            clauses.append(f"{column} = ANY(:f_{column})")
    if filters.decided_from:
        params["f_decided_from"] = filters.decided_from
        clauses.append("(kind <> 'decision' OR decision_date >= :f_decided_from)")
    clauses.append(_in_force_sql(filters.in_force_on, params))
    return "".join(f" AND {c}" for c in clauses)


def _row_to_chunk(row: RowMapping) -> IndexedChunk:
    data = {c: row[c] for c in COLUMNS}
    for key in ("file_numbers", "file_number_keys", "norms"):
        data[key] = tuple(data[key] or ())
    for key in DATE_FIELDS:
        if data[key] is not None and not isinstance(data[key], date):
            data[key] = date.fromisoformat(str(data[key]))
    return IndexedChunk(**data)


_SELECT = "SELECT " + ", ".join(COLUMNS) + " FROM legal.chunks"  # noqa: S608 - constant columns


class PgVectorIndex:
    name = "pgvector"

    def __init__(self, engine: Engine, dim: int) -> None:
        self._engine = engine
        self._dim = dim

    async def _run(self, fn: Callable[[Connection], T]) -> T:
        def work() -> T:
            with self._engine.begin() as conn:
                return fn(conn)

        return await asyncio.to_thread(work)

    async def ensure(self) -> None:
        def check(conn: Connection) -> None:
            present = conn.execute(text("SELECT to_regclass('legal.chunks')")).scalar()
            if present is None:
                raise RuntimeError("legal.chunks missing: run the api migrations (alembic)")

        await self._run(check)

    async def chunk_hashes(self, doc_key: str) -> dict[str, str]:
        def query(conn: Connection) -> dict[str, str]:
            rows = conn.execute(
                text("SELECT id, content_hash FROM legal.chunks WHERE doc_key = :d"),
                {"d": doc_key},
            )
            return {r.id: r.content_hash for r in rows}

        return await self._run(query)

    async def upsert(self, chunks: Sequence[IndexedChunk]) -> None:
        if not chunks:
            return
        for chunk in chunks:
            check_vector(chunk.embedding, self._dim)
        cols = [*COLUMNS, "embedding"]
        values = ", ".join(
            f":{c}" if c != "embedding" else "CAST(:embedding AS vector)" for c in cols
        )
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != "id")
        statement = text(
            f"INSERT INTO legal.chunks ({', '.join(cols)}) VALUES ({values}) "  # noqa: S608
            f"ON CONFLICT (id) DO UPDATE SET {updates}, updated_at = now()"
        )
        rows = []
        for chunk in chunks:
            row: dict[str, Any] = {c: getattr(chunk, c) for c in COLUMNS}
            for key in ("file_numbers", "file_number_keys", "norms"):
                row[key] = list(row[key])
            row["embedding"] = _vector_literal(chunk.embedding)
            rows.append(row)

        await self._run(lambda conn: conn.execute(statement, rows))

    async def delete(self, chunk_ids: Sequence[str]) -> None:
        if chunk_ids:
            await self._run(
                lambda conn: conn.execute(
                    text("DELETE FROM legal.chunks WHERE id = ANY(:ids)"), {"ids": list(chunk_ids)}
                )
            )

    async def search(self, request: SearchRequest) -> list[Hit]:
        check_vector(request.vector, self._dim)

        def query(conn: Connection) -> list[Hit]:
            keyword: list[str] = []
            vector: list[str] = []
            tsq = tsquery_any(request.text)
            if tsq:
                params: dict[str, Any] = {"q": tsq, "n": CANDIDATES}
                where = _filters_sql(request.filters, params)
                keyword = [
                    r.id
                    for r in conn.execute(
                        text(
                            "SELECT id FROM legal.chunks, to_tsquery('german', :q) query "  # noqa: S608
                            f"WHERE tsv @@ query{where} "
                            # ts_rank normalisation 1 = divide by log(length)
                            "ORDER BY ts_rank(tsv, query, 1) DESC, id LIMIT :n"
                        ),
                        params,
                    )
                ]
            if request.vector is not None:
                params = {"v": _vector_literal(request.vector), "n": CANDIDATES}
                where = _filters_sql(request.filters, params)
                vector = [
                    r.id
                    for r in conn.execute(
                        text(
                            "SELECT id FROM legal.chunks "  # noqa: S608
                            f"WHERE embedding IS NOT NULL{where} "
                            "ORDER BY embedding <=> CAST(:v AS vector), id LIMIT :n"
                        ),
                        params,
                    )
                ]
            fused = fuse(keyword, vector, request.top_k)
            if not fused:
                return []
            rows = conn.execute(
                text(f"{_SELECT} WHERE id = ANY(:ids)"), {"ids": [f[0] for f in fused]}
            ).mappings()
            by_id = {r["id"]: _row_to_chunk(r) for r in rows}
            return [
                Hit(by_id[cid], score, kw, vec) for cid, score, kw, vec in fused if cid in by_id
            ]

        return await self._run(query)

    async def _select(self, where: str, params: dict[str, Any]) -> list[IndexedChunk]:
        def query(conn: Connection) -> list[IndexedChunk]:
            rows = conn.execute(text(f"{_SELECT} WHERE {where} ORDER BY doc_key, locator"), params)
            return [_row_to_chunk(r) for r in rows.mappings()]

        return await self._run(query)

    async def get(self, chunk_ids: Sequence[str]) -> list[IndexedChunk]:
        if not chunk_ids:
            return []
        found = {c.id: c for c in await self._select("id = ANY(:ids)", {"ids": list(chunk_ids)})}
        return [found[c] for c in chunk_ids if c in found]

    async def norm(
        self, law_key: str, section_key: str, *, on: date | None = None
    ) -> list[IndexedChunk]:
        params: dict[str, Any] = {"l": law_key, "s": section_key}
        where = f"law_key = :l AND section_key = :s AND {_in_force_sql(on, params)}"
        return await self._select(where, params)

    async def decisions(
        self, *, file_number_key: str | None = None, ecli: str | None = None
    ) -> list[IndexedChunk]:
        if not file_number_key and not ecli:
            return []
        return await self._select(
            "kind = 'decision' AND (:f = ANY(file_number_keys) OR lower(ecli) = lower(:e))",
            {"f": file_number_key or "", "e": ecli or ""},
        )

    async def counts(self) -> dict[str, int]:
        def query(conn: Connection) -> dict[str, int]:
            rows = conn.execute(text("SELECT source, count(*) n FROM legal.chunks GROUP BY source"))
            return {r.source: int(r.n) for r in rows}

        return await self._run(query)
