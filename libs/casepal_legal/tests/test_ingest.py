from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime

from fakes import (
    KSCHG_XML,
    NEURIS,
    FakeSources,
    neuris_decision,
    neuris_member,
    neuris_page,
    oldp_detail,
    oldp_item,
)

from casepal_legal.adapters.eurlex import EurLexStubAdapter
from casepal_legal.adapters.gii import GiiAdapter
from casepal_legal.adapters.neuris import NeurisAdapter
from casepal_legal.adapters.oldp import OldpAdapter
from casepal_legal.config import GiiConfig, NeurisConfig, OldpConfig
from casepal_legal.http import PoliteClient
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.ingest import Ingestor, LegalEmbedder, MemoryStateStore, SourceState
from casepal_legal.model import ChunkDraft, Kind, LegalDocument, SourceId
from casepal_llm.interceptor import RecordingBackend
from casepal_llm.testing import WireEmbeddingRequest
from conftest import NoSleep


async def test_second_run_changes_nothing(
    client: PoliteClient,
    gii_config: GiiConfig,
    ingestor: Ingestor,
    index: MemoryIndex,
    embedder: LegalEmbedder,
) -> None:
    adapter = GiiAdapter(client, gii_config)
    first = await ingestor.run(adapter)
    assert first.status == "ok"
    assert first.documents == 1
    assert first.chunks_written == 5 == first.chunks_embedded
    calls = embedder.calls
    second = await ingestor.run(adapter)
    assert second.unchanged_documents == 1
    assert second.chunks_written == second.chunks_embedded == second.chunks_deleted == 0
    assert embedder.calls == calls  # nothing re-embedded
    assert await index.counts() == {"gii": 5}


async def test_changed_and_removed_paragraphs(
    fake: FakeSources, client: PoliteClient, gii_config: GiiConfig, ingestor: Ingestor,
    index: MemoryIndex,
) -> None:  # fmt: skip
    adapter = GiiAdapter(client, gii_config)
    await ingestor.run(adapter)
    changed = KSCHG_XML.replace("innerhalb von drei Wochen", "innerhalb von vier Wochen")
    start = changed.index('<norm doknr="BJNR004990951BJNE002306308">')
    end = changed.index("</norm>", start) + len("</norm>")
    fake.gii_xml["kschg"] = changed[:start] + changed[end:]  # § 23 repealed from the source
    stats = await ingestor.run(adapter)
    assert stats.chunks_written == 1  # only § 4 changed
    assert stats.chunks_deleted == 2  # § 23 Abs. 1 and Abs. 2
    assert next(c.text for c in await index.norm("kschg", "4")).count("vier Wochen") == 1
    assert await index.norm("kschg", "23") == []


async def test_embeddings_are_public_scope_only(
    client: PoliteClient, gii_config: GiiConfig, recording: RecordingBackend, ingestor: Ingestor
) -> None:
    scopes: list[str] = []
    original = recording.inner.embed

    async def spy(request: WireEmbeddingRequest) -> Sequence[Sequence[float]]:
        scopes.append(request.scope)
        return await original(request)

    recording.inner.embed = spy  # type: ignore[method-assign]
    await ingestor.run(GiiAdapter(client, gii_config))
    assert scopes
    assert set(scopes) == {"public"}
    assert all(r.purpose == "embedding" for r in recording.records)


async def test_watermark_only_after_complete_runs(
    fake: FakeSources, client: PoliteClient, ingestor: Ingestor, state: MemoryStateStore
) -> None:
    fake.neuris_docs["KARE900000001"] = neuris_decision()
    fake.neuris_search = lambda r: neuris_page([neuris_member("KARE900000001")], 1, 0, 50)
    adapter = NeurisAdapter(client, NeurisConfig(base_url=NEURIS, queries=({"court": "BAG"},)))
    partial = await ingestor.run(adapter, limit=1)
    assert partial.status == "partial"
    assert (await state.get("neuris")).watermark is None  # type: ignore[union-attr]
    full = await ingestor.run(adapter)
    assert full.status == "ok"
    assert (await state.get("neuris")).watermark == "2024-05-15"  # type: ignore[union-attr]


async def test_a_capped_backlog_resumes_and_finishes(
    fake: FakeSources,
    client: PoliteClient,
    ingestor: Ingestor,
    state: MemoryStateStore,
    oldp_config: OldpConfig,
) -> None:
    items = [  # newest decision first, as the API lists them
        oldp_item(i, f"2025-03-0{i}T00:00:00Z", decided=f"2025-02-{20 - i:02d}")
        for i in range(1, 7)
    ]
    fake.oldp_pages = [items]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    adapter = OldpAdapter(client, replace(oldp_config, max_documents=2))

    runs = [await ingestor.run(adapter) for _ in range(3)]
    assert [r.status for r in runs] == ["partial", "partial", "ok"]
    # Each night goes on where the last stopped. Cases on the cursor's own decision date do not
    # count against the cap (a date can hold more cases than the cap), hence 3 on the second.
    assert [r.documents for r in runs] == [2, 3, 1]
    assert all(r.unchanged_documents == 0 for r in runs)  # nothing is processed twice
    saved = await state.get("oldp")
    assert saved is not None
    assert saved.resume is None
    assert saved.watermark == "2025-03-06T00:00:00Z"


async def test_a_manual_limited_run_keeps_the_cursor(
    fake: FakeSources,
    client: PoliteClient,
    ingestor: Ingestor,
    state: MemoryStateStore,
    oldp_config: OldpConfig,
) -> None:
    await state.save(
        SourceState("oldp", None, "partial", datetime.now(UTC), resume='{"before": "2025-02-12"}')
    )
    items = [oldp_item(1, "2025-03-01T00:00:00Z", decided="2025-02-12")]
    fake.oldp_pages = [items]
    fake.oldp_details = {"1": oldp_detail(items[0])}
    await ingestor.run(OldpAdapter(client, oldp_config), limit=1)
    saved = await state.get("oldp")
    assert saved is not None
    assert saved.resume == '{"before": "2025-02-12"}'


async def test_unavailable_source_keeps_the_watermark(
    fake: FakeSources, sleeps: NoSleep, ingestor: Ingestor, state: MemoryStateStore
) -> None:
    await state.save(SourceState("neuris", "2024-01-01", "ok", datetime.now(UTC)))
    fake.fail_with = 503
    client = PoliteClient(
        "neuris", per_minute=60_000, transport=fake.transport(), sleep=sleeps, max_attempts=2
    )
    adapter = NeurisAdapter(client, NeurisConfig(base_url=NEURIS, queries=({"court": "BAG"},)))
    stats = await ingestor.run(adapter)
    await client.aclose()
    assert stats.status == "source_unavailable"
    saved = await state.get("neuris")
    assert saved is not None
    assert saved.watermark == "2024-01-01"
    assert saved.last_status == "source_unavailable"


async def test_stub_source_is_reported_not_available(
    ingestor: Ingestor, state: MemoryStateStore
) -> None:
    stats = await ingestor.run(EurLexStubAdapter())
    assert stats.status == "not_available"
    assert stats.documents == 0
    assert (await state.get("eurlex")).last_status == "not_available"  # type: ignore[union-attr]


# --- the same decision from two sources (deduplicated by ECLI) ------------------------------


class _ListAdapter:
    """Yields fixed documents; stands in for a real source in the duplicate tests."""

    def __init__(self, source: SourceId, docs: list[LegalDocument]) -> None:
        self.source = source
        self._docs = docs

    @property
    def available(self) -> bool:
        return True

    async def documents(
        self, *, since: str | None, limit: int | None
    ) -> AsyncIterator[LegalDocument]:
        for doc in self._docs:
            yield doc

    @property
    def watermark(self) -> str | None:
        return None

    @property
    def failures(self) -> int:
        return 0


_ECLI = "ECLI:DE:BAG:2099:010199.U.9AZR999.98.0"  # synthetic


def _decision(source: SourceId, key: str, ecli: str | None) -> LegalDocument:
    return LegalDocument(
        key=f"{source.value}:{key}",
        source=source,
        kind=Kind.DECISION,
        title="Synthetische Entscheidung",
        url=f"https://example.invalid/{key}",
        licence="test",
        ecli=ecli,
        court="BAG",
        file_numbers=("9 AZR 999/98",),
        chunks=(ChunkDraft("leitsatz", "BAG – 9 AZR 999/98", "Synthetischer Leitsatz."),),
    )


async def test_a_decision_already_indexed_from_neuris_is_skipped_from_oldp(
    ingestor: Ingestor, index: MemoryIndex
) -> None:
    await ingestor.run(_ListAdapter(SourceId.NEURIS, [_decision(SourceId.NEURIS, "A", _ECLI)]))
    copy = _decision(SourceId.OLDP, "1", _ECLI.lower())  # ECLIs compare case-insensitively
    stats = await ingestor.run(_ListAdapter(SourceId.OLDP, [copy]))
    assert stats.documents == 1
    assert stats.duplicate_documents == 1
    assert stats.chunks_written == 0
    assert stats.unchanged_documents == 0
    assert await index.counts() == {"neuris": 1}


async def test_the_official_source_replaces_an_earlier_copy(
    ingestor: Ingestor, index: MemoryIndex
) -> None:
    await ingestor.run(_ListAdapter(SourceId.OLDP, [_decision(SourceId.OLDP, "1", _ECLI)]))
    assert await index.counts() == {"oldp": 1}
    stats = await ingestor.run(
        _ListAdapter(SourceId.NEURIS, [_decision(SourceId.NEURIS, "A", _ECLI)])
    )
    assert stats.duplicate_documents == 0
    assert stats.chunks_deleted == 1  # the OLDP copy
    assert await index.counts() == {"neuris": 1}
    again = await ingestor.run(_ListAdapter(SourceId.OLDP, [_decision(SourceId.OLDP, "1", _ECLI)]))
    assert again.duplicate_documents == 1
    assert await index.counts() == {"neuris": 1}


async def test_decisions_without_a_shared_ecli_are_all_kept(
    ingestor: Ingestor, index: MemoryIndex
) -> None:
    await ingestor.run(_ListAdapter(SourceId.NEURIS, [_decision(SourceId.NEURIS, "A", _ECLI)]))
    other = _ECLI.replace("9AZR999", "9AZR998")
    stats = await ingestor.run(
        _ListAdapter(
            SourceId.OLDP,
            [_decision(SourceId.OLDP, "1", None), _decision(SourceId.OLDP, "2", other)],
        )
    )
    assert stats.duplicate_documents == 0
    assert await index.counts() == {"neuris": 1, "oldp": 2}


# --- statute versions (ADR-0024) -----------------------------------------------------------


def _amended(stand: str, text: str = "vier Wochen") -> str:
    return KSCHG_XML.replace("G v. 14.6.2021", f"G v. {stand}").replace("drei Wochen", text)


async def test_a_new_stand_keeps_the_previous_version(
    fake: FakeSources, client: PoliteClient, gii_config: GiiConfig, ingestor: Ingestor,
    index: MemoryIndex,
) -> None:  # fmt: skip
    adapter = GiiAdapter(client, gii_config)
    await ingestor.run(adapter)
    first = await index.norm("kschg", "4")
    assert (first[0].valid_from, first[0].valid_to) == (None, None)

    fake.gii_xml["kschg"] = _amended("1.3.2026")
    stats = await ingestor.run(adapter)
    assert stats.chunks_archived == 5  # every paragraph of the previous version
    now = await index.norm("kschg", "4")
    assert now[0].doc_key == "gii:kschg"
    assert now[0].version_date == now[0].valid_from == date(2026, 3, 1)
    assert "vier Wochen" in now[0].text
    then = await index.norm("kschg", "4", on=date(2024, 1, 1))
    assert then[0].doc_key == "gii:kschg@2021-06-14"
    assert then[0].version_date == date(2021, 6, 14)
    assert (then[0].valid_from, then[0].valid_to) == (None, date(2026, 3, 1))
    assert "drei Wochen" in then[0].text

    again = await ingestor.run(adapter)
    assert again.chunks_archived == 0
    assert again.unchanged_documents == 1

    fake.gii_xml["kschg"] = _amended("1.9.2026", "fünf Wochen")
    await ingestor.run(adapter)
    middle = await index.norm("kschg", "4", on=date(2026, 5, 1))
    assert middle[0].doc_key == "gii:kschg@2026-03-01"
    assert (middle[0].valid_from, middle[0].valid_to) == (date(2026, 3, 1), date(2026, 9, 1))
    assert (await index.norm("kschg", "4", on=date(2024, 1, 1)))[0].doc_key == (
        "gii:kschg@2021-06-14"
    )


async def test_a_correction_under_the_same_stand_replaces_the_text(
    fake: FakeSources, client: PoliteClient, gii_config: GiiConfig, ingestor: Ingestor,
    index: MemoryIndex,
) -> None:  # fmt: skip
    adapter = GiiAdapter(client, gii_config)
    await ingestor.run(adapter)
    fake.gii_xml["kschg"] = KSCHG_XML.replace("drei Wochen", "drei  Wochen (berichtigt)")
    stats = await ingestor.run(adapter)
    assert stats.chunks_archived == 0
    assert await index.counts() == {"gii": 5}


async def test_an_older_stand_is_not_archived_as_a_successor(
    fake: FakeSources, client: PoliteClient, gii_config: GiiConfig, ingestor: Ingestor,
    index: MemoryIndex,
) -> None:  # fmt: skip
    adapter = GiiAdapter(client, gii_config)
    await ingestor.run(adapter)
    fake.gii_xml["kschg"] = _amended("1.1.2020")  # a source glitch, not a new version
    stats = await ingestor.run(adapter)
    assert stats.chunks_archived == 0
    assert await index.counts() == {"gii": 5}
