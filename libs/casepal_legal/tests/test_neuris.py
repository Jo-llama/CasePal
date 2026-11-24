from __future__ import annotations

from datetime import date
from typing import Any

import httpx
import pytest
from fakes import NEURIS, FakeSources, neuris_decision, neuris_member, neuris_page

from casepal_legal.adapters import neuris as neuris_module
from casepal_legal.adapters.base import ParseError
from casepal_legal.adapters.neuris import NeurisAdapter, parse_neuris_decision
from casepal_legal.config import NeurisConfig
from casepal_legal.http import PoliteClient
from casepal_legal.model import Kind, build_chunks


def test_decision_metadata_and_citation() -> None:
    doc = parse_neuris_decision(neuris_decision(), NEURIS)
    assert doc.key == "neuris:KARE900000001"
    assert doc.kind is Kind.DECISION
    assert doc.court == "BAG"
    assert doc.decision_type == "Urteil"
    assert doc.decision_date == date(2024, 5, 15)
    assert doc.file_numbers == ("9 AZR 901/99",)
    assert doc.ecli == "ECLI:DE:BAG:2024:150524.U.9AZR901.99.0"
    assert doc.norms == ("KSchG § 4 S 1", "KSchG § 7")
    assert doc.url == f"{NEURIS}/rechtsprechung/KARE900000001.html"
    assert doc.chunks[0].citation == "BAG, Urteil vom 15.05.2024 – 9 AZR 901/99"


def test_sections_in_reading_order_and_long_grounds_split() -> None:
    doc = parse_neuris_decision(neuris_decision(), NEURIS)
    locators = [c.locator for c in doc.chunks]
    assert locators[:3] == ["leitsatz", "tenor", "tatbestand"]
    grounds = [c for c in doc.chunks if c.locator.startswith("entscheidungsgruende#")]
    assert len(grounds) >= 2
    assert all(len(c.text) <= 1800 for c in grounds)
    assert grounds[0].heading == "Entscheidungsgründe"
    joined = " ".join(c.text for c in grounds)
    assert "Randnummer 1." in joined
    assert "Randnummer 59." in joined


def test_chunks_are_indexable_by_file_number_and_ecli() -> None:
    chunks = build_chunks(parse_neuris_decision(neuris_decision(), NEURIS))
    assert {c.file_number_keys for c in chunks} == {("9azr901/99",)}
    assert all(c.ecli for c in chunks)


def test_html_sections_are_converted() -> None:
    doc = parse_neuris_decision(
        neuris_decision(leitsatz="<p>Erster Satz.</p><p>Zweiter&nbsp;Satz.</p>"), NEURIS
    )
    assert doc.chunks[0].text == "Erster Satz.\nZweiter Satz."


def test_decision_without_text_is_rejected() -> None:
    empty = {k: None for k in ("leitsatz", "tenor", "tatbestand", "entscheidungsgruende")}
    with pytest.raises(ParseError):
        parse_neuris_decision(neuris_decision(**empty), NEURIS)
    with pytest.raises(ParseError):
        parse_neuris_decision(neuris_decision(dokumentNummer=None), NEURIS)


def _search(pages: dict[int, list[dict[str, Any]]], total: int, size: int):
    def handler(request: httpx.Request) -> dict[str, Any]:
        page = int(request.url.params["pageIndex"])
        return neuris_page(pages.get(page, []), total, page, size)

    return handler


async def test_paginates_with_filters_and_dedupes(
    fake: FakeSources, client: PoliteClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(neuris_module, "PAGE_SIZE", 2)
    numbers = ["KARE900000001", "KARE900000002", "KARE900000003"]
    for n in numbers:
        fake.neuris_docs[n] = neuris_decision(n)
    fake.neuris_search = _search(
        {0: [neuris_member(numbers[0]), neuris_member(numbers[1])], 1: [neuris_member(numbers[2])]},
        total=3,
        size=2,
    )
    config = NeurisConfig(
        base_url=NEURIS,
        queries=({"court": "BAG", "searchTerm": "Kündigung"}, {"court": "BAG", "searchTerm": "x"}),
    )
    adapter = NeurisAdapter(client, config)
    docs = [d async for d in adapter.documents()]
    assert [d.key for d in docs] == [f"neuris:{n}" for n in numbers]  # second query: all seen
    searches = [r for r in fake.requests if r.url.path == "/v1/rechtsprechung"]
    first = searches[0].url.params
    assert first["court"] == "BAG"
    assert first["searchTerm"] == "Kündigung"
    assert first["dateFrom"] == "2010-01-01"
    assert first["size"] == "2"
    assert [r.url.params["pageIndex"] for r in searches[:2]] == ["0", "1"]
    assert adapter.watermark == "2024-05-15"
    assert adapter.complete


async def test_rescans_recent_months_after_watermark(
    fake: FakeSources, client: PoliteClient
) -> None:
    fake.neuris_search = _search({}, total=0, size=50)
    config = NeurisConfig(base_url=NEURIS, rescan_days=180, queries=({"court": "BAG"},))
    adapter = NeurisAdapter(client, config)
    assert [d async for d in adapter.documents(since="2025-06-30")] == []
    assert fake.requests[0].url.params["dateFrom"] == "2025-01-01"


async def test_unparseable_decision_is_counted_and_skipped(
    fake: FakeSources, client: PoliteClient
) -> None:
    fake.neuris_docs["KARE900000001"] = {"dokumentNummer": "KARE900000001"}  # no text at all
    fake.neuris_docs["KARE900000002"] = neuris_decision("KARE900000002")
    fake.neuris_search = _search(
        {0: [neuris_member("KARE900000001"), neuris_member("KARE900000002")]}, total=2, size=50
    )
    adapter = NeurisAdapter(client, NeurisConfig(base_url=NEURIS, queries=({"court": "BAG"},)))
    docs = [d async for d in adapter.documents()]
    assert [d.key for d in docs] == ["neuris:KARE900000002"]
    assert adapter.failures == 1


async def test_document_cap_marks_the_run_incomplete(
    fake: FakeSources, client: PoliteClient
) -> None:
    for n in ("KARE900000001", "KARE900000002"):
        fake.neuris_docs[n] = neuris_decision(n)
    fake.neuris_search = _search(
        {0: [neuris_member("KARE900000001"), neuris_member("KARE900000002")]}, total=2, size=50
    )
    config = NeurisConfig(base_url=NEURIS, max_documents=1, queries=({"court": "BAG"},))
    adapter = NeurisAdapter(client, config)
    assert len([d async for d in adapter.documents()]) == 1
    assert not adapter.complete


async def test_eli_lookup_is_cached(fake: FakeSources, client: PoliteClient) -> None:
    adapter = NeurisAdapter(client, NeurisConfig(base_url=NEURIS))
    assert await adapter.eli_for("KSchG") == "eli/bund/bgbl-1/1951/s499"
    assert await adapter.eli_for("KSchG") == "eli/bund/bgbl-1/1951/s499"
    assert await adapter.eli_for("GibtsNichtG") is None
    assert fake.paths().count("/v1/legislation") == 2
