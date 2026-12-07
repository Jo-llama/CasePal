"""The SearchIndex contract (ADR-0009). Every backend must pass the same tests.

* memory: always
* pgvector: with CASEPAL_TEST_PG_URL (CI migrations job; locally the compose Postgres). The tests
  use their own database ``casepal_legal_test`` and recreate the ``legal`` schema.
* azure: nightly, with CASEPAL_TEST_AZURE_SEARCH_ENDPOINT (Entra token, or _KEY locally);
  a temporary index is created and deleted.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date

import pytest
from fakes import GII, KSCHG_XML, NEURIS, neuris_decision
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from casepal_legal.adapters.gii import parse_gii
from casepal_legal.adapters.neuris import parse_neuris_decision
from casepal_legal.config import GiiLaw
from casepal_legal.index.base import SearchFilters, SearchIndex, SearchRequest
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import IndexedChunk, build_chunks, chunk_id, file_number_key
from casepal_llm.testing import hashed_embedding

DIM = 16


def _embed(chunks: list[IndexedChunk]) -> list[IndexedChunk]:
    return [c.with_embedding(tuple(hashed_embedding(c.embedding_input, DIM))) for c in chunks]


def corpus() -> list[IndexedChunk]:
    statute = build_chunks(parse_gii(KSCHG_XML.encode(), GiiLaw("kschg"), GII))
    old = build_chunks(
        parse_neuris_decision(
            neuris_decision(
                "KARE900000009",
                datum="2012-02-02",
                aktenzeichenListe=["2 AZR 909/99"],
                ecli="ECLI:DE:BAG:2012:020212.U.2AZR909.99.0",
                leitsatz="Eine Abmahnung ist vor einer verhaltensbedingten Kündigung erforderlich.",
            ),
            NEURIS,
        )
    )
    new = build_chunks(parse_neuris_decision(neuris_decision(), NEURIS))
    return _embed(statute + old + new)


def _pg_index() -> SearchIndex:
    from casepal_legal.index.pg import (
        PgVectorIndex,
        schema_v1_statements,
        schema_v2_statements,
        schema_v3_statements,
    )

    url = make_url(os.environ["CASEPAL_TEST_PG_URL"])
    test_url = url.set(database="casepal_legal_test")
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = 'casepal_legal_test'")
        ).first()
        if not exists:
            conn.execute(text("CREATE DATABASE casepal_legal_test"))
    admin.dispose()
    engine = create_engine(test_url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS legal CASCADE"))
        for statement in [
            *schema_v1_statements(DIM),
            *schema_v2_statements(),
            *schema_v3_statements(),
        ]:
            conn.execute(text(statement))
    return PgVectorIndex(engine, DIM)


async def _azure_index() -> SearchIndex:
    from casepal_legal.index.azure import AzureSearchIndex

    endpoint = os.environ["CASEPAL_TEST_AZURE_SEARCH_ENDPOINT"]
    name = f"casepal-contract-{secrets.token_hex(4)}"
    key = os.environ.get("CASEPAL_TEST_AZURE_SEARCH_KEY")
    if key:
        index = AzureSearchIndex(endpoint, name, DIM, api_key=key)
    else:  # nightly: OIDC login, managed-identity style token
        from azure.identity.aio import DefaultAzureCredential

        credential = DefaultAzureCredential()

        async def token() -> str:
            return (await credential.get_token("https://search.azure.com/.default")).token

        index = AzureSearchIndex(endpoint, name, DIM, token_provider=token)
    await index.ensure()
    return index


BACKENDS = [
    pytest.param("memory", id="memory"),
    pytest.param(
        "pgvector",
        id="pgvector",
        marks=[
            pytest.mark.pg,
            pytest.mark.skipif(
                not os.environ.get("CASEPAL_TEST_PG_URL"), reason="CASEPAL_TEST_PG_URL not set"
            ),
        ],
    ),
    pytest.param(
        "azure",
        id="azure",
        marks=[
            pytest.mark.azure,
            pytest.mark.skipif(
                not os.environ.get("CASEPAL_TEST_AZURE_SEARCH_ENDPOINT"),
                reason="Azure AI Search not configured (nightly)",
            ),
        ],
    ),
]


@pytest.fixture(params=BACKENDS)
async def backend(request: pytest.FixtureRequest) -> AsyncIterator[SearchIndex]:
    name = request.param
    if name == "memory":
        index: SearchIndex = MemoryIndex(DIM)
    elif name == "pgvector":
        index = _pg_index()
    else:
        index = await _azure_index()
    await index.ensure()
    yield index
    if name == "azure":
        await index._call("DELETE", f"/indexes/{index._index}")  # type: ignore[attr-defined]
        await index.aclose()  # type: ignore[attr-defined]


@pytest.fixture
async def filled(backend: SearchIndex) -> SearchIndex:
    await backend.upsert(corpus())
    if backend.name == "azure_ai_search":  # indexing is near-real-time
        import asyncio

        await asyncio.sleep(3)
    return backend


async def test_upsert_get_hashes_delete(backend: SearchIndex) -> None:
    chunks = corpus()
    await backend.upsert(chunks)
    await backend.upsert(chunks[:2])  # idempotent: same ids overwrite
    hashes = await backend.chunk_hashes("gii:kschg")
    statute = [c for c in chunks if c.doc_key == "gii:kschg"]
    assert hashes == {c.id: c.content_hash for c in statute}
    got = await backend.get([statute[1].id, statute[0].id, "missing"])
    assert [c.id for c in got] == [statute[1].id, statute[0].id]
    assert got[0].citation == statute[1].citation
    assert got[0].version_date == date(2021, 6, 14)
    await backend.delete([statute[0].id])
    assert statute[0].id not in await backend.chunk_hashes("gii:kschg")
    counts = await backend.counts()
    assert counts == {"gii": len(statute) - 1, "neuris": len(chunks) - len(statute)}


async def test_keyword_search_finds_the_norm(filled: SearchIndex) -> None:
    hits = await filled.search(SearchRequest("Klage innerhalb von drei Wochen nach Zugang"))
    statutes = [h for h in hits if h.chunk.kind == "statute"]
    assert statutes[0].chunk.citation == "§ 4 KSchG"


async def test_vector_search_finds_the_nearest_chunk(filled: SearchIndex) -> None:
    target = next(c for c in corpus() if c.citation == "§ 23 Abs. 1 KSchG")
    hits = await filled.search(SearchRequest("", vector=target.embedding, top_k=3))
    assert hits[0].chunk.id == target.id


async def test_hybrid_fusion_prefers_chunks_found_by_both(filled: SearchIndex) -> None:
    target = next(c for c in corpus() if c.locator == "§ 1 Abs. 2")
    query = "sozial ungerechtfertigt Gründe Person Verhalten betriebliche Erfordernisse"
    hits = await filled.search(SearchRequest(query, vector=target.embedding, top_k=5))
    assert hits[0].chunk.id == target.id
    if filled.name != "azure_ai_search":  # Azure fuses internally and reports no ranks
        assert hits[0].keyword_rank is not None
        assert hits[0].vector_rank is not None


async def test_filters(filled: SearchIndex) -> None:
    query = "Kündigung Klagefrist Abmahnung"
    decisions = await filled.search(
        SearchRequest(query, filters=SearchFilters(kinds=("decision",)), top_k=50)
    )
    assert decisions
    assert {h.chunk.kind for h in decisions} == {"decision"}
    recent = await filled.search(
        SearchRequest(query, filters=SearchFilters(decided_from=date(2020, 1, 1)), top_k=50)
    )
    assert "neuris:KARE900000009" not in {h.chunk.doc_key for h in recent}  # decided 2012
    assert "gii:kschg" in {h.chunk.doc_key for h in recent}  # statutes are not date-filtered
    only_kschg = await filled.search(
        SearchRequest(query, filters=SearchFilters(law_keys=("kschg",)), top_k=50)
    )
    assert {h.chunk.doc_key for h in only_kschg} == {"gii:kschg"}
    neuris = await filled.search(
        SearchRequest(query, filters=SearchFilters(sources=("neuris",)), top_k=50)
    )
    assert {h.chunk.source for h in neuris} == {"neuris"}


async def test_norm_lookup_returns_every_paragraph(filled: SearchIndex) -> None:
    found = await filled.norm("kschg", "1")
    assert [c.citation for c in found] == ["§ 1 Abs. 1 KSchG", "§ 1 Abs. 2 KSchG"]
    assert await filled.norm("kschg", "99") == []
    assert await filled.norm("bgb", "1") == []


async def test_decision_lookup_by_file_number_and_ecli(filled: SearchIndex) -> None:
    by_number = await filled.decisions(file_number_key=file_number_key("2 AZR  909 / 99"))
    assert by_number
    assert {c.doc_key for c in by_number} == {"neuris:KARE900000009"}
    by_ecli = await filled.decisions(ecli="ecli:de:bag:2012:020212.u.2azr909.99.0")
    assert {c.doc_key for c in by_ecli} == {"neuris:KARE900000009"}
    assert await filled.decisions(file_number_key="1azr1/00") == []
    assert await filled.decisions() == []


async def test_pseudonym_tokens_and_operators_in_queries_are_harmless(filled: SearchIndex) -> None:
    hits = await filled.search(SearchRequest('[PERSON_1] Klage | drei & Wochen ! (Zugang) "x'))
    assert any(h.chunk.citation == "§ 4 KSchG" for h in hits)
    assert await filled.search(SearchRequest("[PERSON_1] [ARBEITGEBER_1]")) == []


async def test_dimension_mismatch_is_refused(backend: SearchIndex) -> None:
    bad = replace(corpus()[0], embedding=(0.1, 0.2))
    with pytest.raises(ValueError, match="dimension"):
        await backend.upsert([bad])
    with pytest.raises(ValueError, match="dimension"):
        await backend.search(SearchRequest("x", vector=[0.1]))


# --- statute versions (ADR-0024) -----------------------------------------------------------

CHANGED = date(2021, 6, 14)  # the current Stand of the fixture KSchG
OLD_KEY = "gii:kschg@2008-03-26"


def versions() -> list[IndexedChunk]:
    """The fixture KSchG twice: an archived version (Stand 2008) and the current one."""
    current = [c for c in corpus() if c.doc_key == "gii:kschg"]
    old = [
        replace(
            c,
            id=chunk_id(OLD_KEY, c.locator),
            doc_key=OLD_KEY,
            text=c.text.replace("drei Wochen", "zwei Wochen"),
            version_date=date(2008, 3, 26),
            valid_to=CHANGED,
        )
        for c in current
    ]
    decisions = [c for c in corpus() if c.kind == "decision"]
    return [*_embed(old), *(replace(c, valid_from=CHANGED) for c in current), *decisions]


@pytest.fixture
async def versioned(backend: SearchIndex) -> SearchIndex:
    await backend.upsert(versions())
    if backend.name == "azure_ai_search":
        import asyncio

        await asyncio.sleep(3)
    return backend


async def test_norm_lookup_picks_the_version_in_force(versioned: SearchIndex) -> None:
    now = await versioned.norm("kschg", "4")
    assert [(c.doc_key, c.version_date) for c in now] == [("gii:kschg", CHANGED)]
    then = await versioned.norm("kschg", "4", on=date(2015, 1, 1))
    assert [c.doc_key for c in then] == [OLD_KEY]
    assert then[0].valid_to == CHANGED
    assert "zwei Wochen" in then[0].text
    assert [c.doc_key for c in await versioned.norm("kschg", "4", on=CHANGED)] == ["gii:kschg"]
    # the oldest stored version also stands for the time before it: nothing older is known
    assert [c.doc_key for c in await versioned.norm("kschg", "4", on=date(1990, 1, 1))] == [OLD_KEY]


async def test_search_sees_one_version_and_every_decision(versioned: SearchIndex) -> None:
    query = "Kündigung Klage innerhalb Wochen nach Zugang"
    now = {h.chunk.doc_key for h in await versioned.search(SearchRequest(query, top_k=50))}
    assert "gii:kschg" in now
    assert OLD_KEY not in now
    then = {
        h.chunk.doc_key
        for h in await versioned.search(
            SearchRequest(query, filters=SearchFilters(in_force_on=date(2015, 1, 1)), top_k=50)
        )
    }
    assert OLD_KEY in then
    assert "gii:kschg" not in then
    assert "neuris:KARE900000001" in then  # decisions have no versions
