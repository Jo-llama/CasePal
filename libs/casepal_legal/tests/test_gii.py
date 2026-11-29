from __future__ import annotations

from datetime import date

import pytest
from fakes import GII, KSCHG_XML, TOC_XML, FakeSources, zipped

from casepal_legal.adapters.base import ParseError
from casepal_legal.adapters.gii import (
    GiiAdapter,
    parse_gii,
    parse_toc,
    section_allowed,
    unzip_single_xml,
)
from casepal_legal.adapters.neuris import NeurisAdapter
from casepal_legal.config import GiiConfig, GiiLaw, NeurisConfig
from casepal_legal.http import PoliteClient
from casepal_legal.model import Kind, SourceId, build_chunks


def _doc():
    return parse_gii(KSCHG_XML.encode(), GiiLaw("kschg"), GII)


def test_toc_maps_slug_to_https_zip() -> None:
    assert parse_toc(TOC_XML.encode()) == {
        "kschg": f"{GII}/kschg/xml.zip",
        "bgb": f"{GII}/bgb/xml.zip",
    }


def test_law_metadata_and_version_date() -> None:
    doc = _doc()
    assert doc.key == "gii:kschg"
    assert doc.source is SourceId.GII
    assert doc.kind is Kind.STATUTE
    assert doc.law == "KSchG"
    assert doc.title == "Kündigungsschutzgesetz"
    assert doc.version_date == date(2021, 6, 14)  # Stand, not the Neufassung
    assert doc.version_note == "Zuletzt geändert durch Art. 2 G v. 14.6.2021 I 1762"
    assert "§ 5 UrhG" in doc.licence


def test_chunks_per_paragraph_with_citations_and_links() -> None:
    chunks = {c.locator: c for c in _doc().chunks}
    # structure headings (gliederungseinheit) and the law's head norm are not chunks
    assert list(chunks) == ["§ 1 Abs. 1", "§ 1 Abs. 2", "§ 4", "§ 23 Abs. 1", "§ 23 Abs. 2"]
    assert chunks["§ 1 Abs. 2"].citation == "§ 1 Abs. 2 KSchG"
    assert chunks["§ 1 Abs. 2"].text.startswith("(2) Sozial ungerechtfertigt")
    assert chunks["§ 1 Abs. 2"].heading == "Sozial ungerechtfertigte Kündigungen"
    assert chunks["§ 1 Abs. 2"].paragraph == "2"
    assert chunks["§ 4"].citation == "§ 4 KSchG"  # one unnumbered paragraph → whole §
    assert "innerhalb von drei Wochen" in chunks["§ 4"].text
    assert chunks["§ 4"].url == f"{GII}/kschg/__4.html"


def test_lists_are_flattened_readably() -> None:
    text = {c.locator: c for c in _doc().chunks}["§ 23 Abs. 2"].text
    assert "1. mit einer regelmäßigen wöchentlichen Arbeitszeit" in text
    assert "2. nicht mehr als 30 Stunden mit 0,75" in text
    assert text.endswith("zu berücksichtigen.")


def test_index_chunks_get_lookup_keys() -> None:
    chunks = {c.locator: c for c in build_chunks(_doc())}
    assert chunks["§ 4"].law_key == "kschg"
    assert chunks["§ 4"].section_key == "4"
    assert chunks["§ 1 Abs. 2"].section_key == "1"
    assert chunks["§ 4"].version_date == date(2021, 6, 14)
    assert len({c.id for c in chunks.values()}) == len(chunks)


@pytest.mark.parametrize(
    ("section", "ranges", "allowed"),
    [
        ("§ 622", ["611-630h"], True),
        ("§ 630h", ["611-630h"], True),
        ("§ 611a", ["611-630h"], True),
        ("§ 631", ["611-630h"], False),
        ("§ 610", ["611-630h"], False),
        ("§ 623", ["623"], True),
        ("§ 626", ["623"], False),
        ("§ 1", [], True),
    ],
)
def test_section_filter(section: str, ranges: list[str], allowed: bool) -> None:
    assert section_allowed(section, ranges) is allowed


def test_section_filter_applies_when_parsing() -> None:
    doc = parse_gii(KSCHG_XML.encode(), GiiLaw("kschg", sections=("4",)), GII)
    assert [c.locator for c in doc.chunks] == ["§ 4"]


def test_entity_expansion_is_refused() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaaaaaaaa">'
        '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><dokumente><norm>&b;</norm></dokumente>'
    )
    with pytest.raises(ParseError):
        parse_gii(bomb.encode(), GiiLaw("x"), GII)


def test_zip_must_contain_one_xml() -> None:
    assert unzip_single_xml(zipped("<a/>")) == b"<a/>"
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.xml", "<a/>")
        archive.writestr("b.xml", "<b/>")
    with pytest.raises(ParseError):
        unzip_single_xml(buffer.getvalue())
    with pytest.raises(ParseError):
        unzip_single_xml(b"not a zip")


async def test_adapter_reads_toc_then_law_and_adds_eli(
    fake: FakeSources, client: PoliteClient
) -> None:
    config = GiiConfig(base_url=GII, laws=(GiiLaw("kschg"), GiiLaw("gibtsnicht")))
    neuris = NeurisAdapter(client, NeurisConfig())
    adapter = GiiAdapter(client, config, eli=neuris)
    docs = [d async for d in adapter.documents()]
    assert [d.key for d in docs] == ["gii:kschg"]
    assert docs[0].eli == "eli/bund/bgbl-1/1951/s499"  # work ELI from NeuRIS
    assert adapter.failures == 1  # the slug missing from the TOC
    assert fake.paths()[:2] == ["/gii-toc.xml", "/kschg/xml.zip"]
