from __future__ import annotations

import pytest
from fakes import GII, KSCHG_XML, NEURIS, neuris_decision

from casepal_legal.adapters.gii import parse_gii
from casepal_legal.adapters.neuris import parse_neuris_decision
from casepal_legal.citations import EXCERPT_CHARS, CitationVerifier, extract, strip_decisions
from casepal_legal.config import GiiLaw
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import IndexedChunk, build_chunks


def _norms(text: str) -> list[tuple[str | None, str | None, str | None]]:
    return [(c.law, c.section, c.paragraph) for c in extract(text) if c.kind == "norm"]


def test_norm_forms() -> None:
    assert _norms("nach § 4 S. 1 KSchG") == [("KSchG", "§ 4", None)]
    assert _norms("gemäß § 1 Abs. 2 S. 1 KSchG") == [("KSchG", "§ 1", "2")]
    assert _norms("§§ 187 Abs. 1, 188 Abs. 2 BGB") == [("BGB", "§ 187", "1"), ("BGB", "§ 188", "2")]
    assert _norms("§ 168 SGB IX") == [("SGB IX", "§ 168", None)]
    assert _norms("§ 1a KSchG und § 9 KSchG") == [("KSchG", "§ 1a", None), ("KSchG", "§ 9", None)]
    assert _norms("Art. 12 GG") == [("GG", "Art. 12", None)]
    assert _norms("nach § 4 bleibt") == [(None, "§ 4", None)]
    assert _norms("§ 5 GmbH") == [(None, "§ 5", None)]  # a company form is not a law


def test_a_list_after_one_section_sign_continues_its_level() -> None:
    # demo report: "Abs. 1 und 2" are two Absätze of § 622, not § 622 Abs. 1 and § 2 BGB
    assert _norms("§ 622 Abs. 1 und 2 BGB") == [("BGB", "§ 622", "1"), ("BGB", "§ 622", "2")]
    assert _norms("§ 622 Abs. 4 und 5 BGB") == [("BGB", "§ 622", "4"), ("BGB", "§ 622", "5")]
    assert _norms("§ 622 Abs. 2, 3 BGB") == [("BGB", "§ 622", "2"), ("BGB", "§ 622", "3")]
    # a list of Sätze stays in its Absatz
    assert _norms("§ 1 Abs. 2 S. 1 und 2 KSchG") == [("KSchG", "§ 1", "2"), ("KSchG", "§ 1", "2")]
    # after "§§" a number is a section
    assert _norms("§§ 187 Abs. 1, 188 Abs. 2 BGB") == [("BGB", "§ 187", "1"), ("BGB", "§ 188", "2")]
    assert _norms("§§ 1, 23 KSchG") == [("KSchG", "§ 1", None), ("KSchG", "§ 23", None)]


def test_following_sections_keep_their_law() -> None:
    # demo report: "§§ 307 ff. BGB" lost its law ("§ 307 (Gesetz fehlt)")
    assert _norms("kontrollfähig (§§ 307 ff. BGB, BAG 6 AZR 82/14)") == [("BGB", "§ 307", None)]
    assert _norms("§ 622 f. BGB") == [("BGB", "§ 622", None)]
    assert _norms("§ 1 Abs. 2 ff. KSchG") == [("KSchG", "§ 1", "2")]
    assert _norms("§§ 305 ff. des BGB") == [("BGB", "§ 305", None)]


def test_decisions_and_quotes() -> None:
    found = extract(
        "So BAG, Urteil vom 15.05.2024 – 9 AZR 901/99 (ECLI:DE:BAG:2024:150524.U.9AZR901.99.0): "
        "„die dreiwöchige Klagefrist beginnt mit dem Zugang“."
    )
    kinds = [c.kind for c in found]
    assert kinds == ["file_number", "ecli", "quote"]
    assert found[0].value == "9 AZR 901/99"


@pytest.mark.parametrize(
    ("text", "expected", "removed"),
    [
        (  # the second of two in a bracket, with court, date and Randnummer
            "Kenntnis (vgl. BAG 13.06.2019 – 6 AZR 459/18, Rn. 23; BAG 26.01.2017 – 6 AZR 442/16, "
            "Rn. 23).",
            "Kenntnis (vgl. BAG 13.06.2019 – 6 AZR 459/18, Rn. 23).",
            ["BAG 26.01.2017 – 6 AZR 442/16, Rn. 23"],
        ),
        (  # the first in a bracket
            "zulässig (vgl. BAG 2 AZR 356/21, BAG 2 AZR 541/09).",
            "zulässig (vgl. BAG 2 AZR 541/09).",
            ["BAG 2 AZR 356/21"],
        ),
        (  # the only one: the bracket goes
            "vertragsgerecht zu erfüllen (vgl. BAG 18.01.2007 – 2 AZR 731/05).",
            "vertragsgerecht zu erfüllen.",
            ["BAG 18.01.2007 – 2 AZR 731/05"],
        ),
        (  # a source label stays
            "willkürlich (vgl. BAG 2 AZR 379/12, Rn. 15; [Q11]).",
            "willkürlich (vgl. [Q11]).",
            ["BAG 2 AZR 379/12, Rn. 15"],
        ),
        (  # joined by a word
            "Vgl. § 999 BGB und BAG 9 AZR 111/11 sowie BAG 2 AZR 977/99.",
            "Vgl. § 999 BGB sowie BAG 2 AZR 977/99.",
            ["BAG 9 AZR 111/11"],
        ),
        (  # in the running text: a visible marker instead of a broken sentence
            "führen nach BAG, Urteil vom 13.06.2019 – 6 AZR 459/18 nicht zur Unwirksamkeit",
            "führen nach [ungeprüfte Entscheidung entfernt] nicht zur Unwirksamkeit",
            ["BAG, Urteil vom 13.06.2019 – 6 AZR 459/18"],
        ),
        (  # an ECLI
            "So schon ECLI:DE:BAG:2019:130619.U.6AZR459.18.0.",
            "So schon [ungeprüfte Entscheidung entfernt].",
            ["ECLI:DE:BAG:2019:130619.U.6AZR459.18.0"],
        ),
    ],
)
def test_unchecked_decisions_are_taken_out_of_the_text(
    text: str, expected: str, removed: list[str]
) -> None:
    unchecked = {"6 AZR 442/16", "2 AZR 356/21", "2 AZR 731/05", "2 AZR 379/12", "9 AZR 111/11"}
    if "nach BAG" in text or "ECLI" in text:
        unchecked = {"6 AZR 459/18", "ECLI:DE:BAG:2019:130619.U.6AZR459.18.0"}
    assert strip_decisions(text, unchecked) == (expected, removed)


def test_stripping_leaves_other_text_alone() -> None:
    text = "Nach § 4 S. 1 KSchG (vgl. BAG 6 AZR 459/18) gilt die Frist."
    assert strip_decisions(text, {"9 AZR 111/11"}) == (text, [])


@pytest.fixture
async def setup() -> tuple[CitationVerifier, list[IndexedChunk]]:
    index = MemoryIndex()
    statute = build_chunks(parse_gii(KSCHG_XML.encode(), GiiLaw("kschg"), GII))
    decision = build_chunks(parse_neuris_decision(neuris_decision(), NEURIS))
    await index.upsert(statute + decision)
    return CitationVerifier(index), statute + decision


async def test_verification(setup: tuple[CitationVerifier, list[IndexedChunk]]) -> None:
    verifier, provided = setup
    text = (
        "Die Klage ist nach § 4 S. 1 KSchG binnen drei Wochen zu erheben; § 1 Abs. 2 KSchG; "
        "§ 1 Abs. 9 KSchG; § 999 BGB; nach § 4 allein; BAG 9 AZR 901/99; BAG 7 AZR 123/98; "
        "„innerhalb von drei Wochen nach Zugang der schriftlichen Kündigung Klage“; "
        "„innerhalb von vier Wochen nach Zugang der schriftlichen Kündigung Klage“."
    )
    result = {c.display: (c.status, c.reason) for c in await verifier.check(text, provided)}
    assert result["§ 4 KSchG"] == ("verified", "found")
    assert result["§ 1 Abs. 2 KSchG"] == ("verified", "found")
    assert result["§ 1 Abs. 9 KSchG"] == ("unverified", "paragraph_missing")
    assert result["§ 999 BGB"] == ("unverified", "not_in_index")
    assert result["§ 4 (Gesetz fehlt)"] == ("unverified", "law_missing")
    assert result["BAG, Urteil vom 15.05.2024 – 9 AZR 901/99"] == ("verified", "found")
    assert result["7 AZR 123/98"] == ("unverified", "not_in_index")
    statuses = [c for c in await verifier.check(text, provided) if c.citation.kind == "quote"]
    assert [q.status for q in statuses] == ["verified", "unverified"]


async def test_a_verified_citation_carries_the_source_text(
    setup: tuple[CitationVerifier, list[IndexedChunk]],
) -> None:
    verifier, provided = setup
    text = (
        "Nach § 4 S. 1 KSchG (BAG 9 AZR 901/99) gilt: "
        "„innerhalb von drei Wochen nach Zugang der schriftlichen Kündigung Klage“; § 999 BGB."
    )
    checked = {c.display: c for c in await verifier.check(text, provided)}
    norm = checked["§ 4 KSchG"]
    assert "drei Wochen" in (norm.excerpt or "")
    assert norm.as_dict()["excerpt"] == norm.excerpt
    assert checked["BAG, Urteil vom 15.05.2024 – 9 AZR 901/99"].excerpt
    quote = next(c for c in checked.values() if c.citation.kind == "quote")
    assert "innerhalb von drei Wochen" in (quote.excerpt or "")
    assert quote.as_dict()["highlight"] == quote.citation.value
    assert checked["§ 999 BGB"].excerpt is None
    assert all(len(c.excerpt or "") <= EXCERPT_CHARS + 2 for c in checked.values())


async def test_quotes_must_come_from_provided_sources(
    setup: tuple[CitationVerifier, list[IndexedChunk]],
) -> None:
    verifier, provided = setup
    quote = "„innerhalb von drei Wochen nach Zugang der schriftlichen Kündigung Klage“"
    other = [c for c in provided if c.citation != "§ 4 KSchG"]
    checked = await verifier.check(quote, other)
    assert checked[0].status == "unverified"
    assert checked[0].reason == "not_in_sources"


async def test_verified_but_not_provided_is_marked(
    setup: tuple[CitationVerifier, list[IndexedChunk]],
) -> None:
    verifier, provided = setup
    checked = await verifier.check("§ 23 KSchG", [c for c in provided if c.section == "§ 4"])
    assert checked[0].status == "verified"
    assert checked[0].provided is False


async def test_a_norm_resolves_against_the_version_in_force_on_the_date() -> None:
    from dataclasses import replace
    from datetime import date

    from casepal_legal.model import chunk_id

    index = MemoryIndex()
    current = build_chunks(parse_gii(KSCHG_XML.encode(), GiiLaw("kschg"), GII))
    changed = date(2021, 6, 14)
    old = [
        replace(
            c,
            id=chunk_id("gii:kschg@2008-03-26", c.locator),
            doc_key="gii:kschg@2008-03-26",
            version_date=date(2008, 3, 26),
            valid_to=changed,
        )
        for c in current
    ]
    await index.upsert([*old, *(replace(c, valid_from=changed) for c in current)])
    verifier = CitationVerifier(index)
    now = await verifier.check("§ 4 KSchG", [])
    then = await verifier.check("§ 4 KSchG", [], on=date(2015, 1, 1))
    assert now[0].version_date == "2021-06-14"
    assert then[0].version_date == "2008-03-26"
    assert set(then[0].chunk_ids) == {c.id for c in old if c.section == "§ 4"}
