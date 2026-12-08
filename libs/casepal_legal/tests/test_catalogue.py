from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from fakes import GII, KSCHG_XML, NEURIS, neuris_decision

from casepal_core.sealed import PublicLegalText, ReceiptKey
from casepal_legal.adapters.gii import parse_gii
from casepal_legal.adapters.neuris import parse_neuris_decision
from casepal_legal.catalogue import IssueCatalogue
from casepal_legal.config import GiiLaw
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.model import build_chunks
from casepal_legal.retrieve import Retriever
from casepal_llm import LLMClient

CATALOGUE = Path(__file__).resolve().parents[3] / "config/legal/issues/kuendigung.yaml"
ALWAYS = {"klagefrist", "zugang", "schriftform", "anwendbarkeit_kschg", "soziale_rechtfertigung",
          "kuendigungsfrist"}  # fmt: skip


@pytest.fixture
def catalogue(receipts: ReceiptKey) -> IssueCatalogue:
    return IssueCatalogue.load(CATALOGUE, receipts)


def _keys(catalogue: IssueCatalogue, facts: dict[str, list[str]]) -> set[str]:
    return {s.issue.key for s in catalogue.select(facts)}


def test_always_issues(catalogue: IssueCatalogue) -> None:
    assert _keys(catalogue, {}) == ALWAYS


@pytest.mark.parametrize(
    ("facts", "expected", "absent"),
    [
        ({"betriebsrat": ["Ja, es gibt einen Betriebsrat."]}, {"betriebsrat"}, set()),
        ({"betriebsrat": ["Nein, gibt es nicht."]}, set(), {"betriebsrat"}),
        ({"betriebsrat": ["Weiß ich nicht."]}, set(), {"betriebsrat"}),
        ({"betriebsrat": ["Es gibt keinen Betriebsrat."]}, set(), {"betriebsrat"}),
        # D3 rehearsal: wordings without "ja" that still say there is a works council
        (
            {"betriebsrat": ["Frau [PERSON_3] vom Betriebsrat: erst am 13.11.2026 informiert"]},
            {"betriebsrat"},
            set(),
        ),
        (
            {"betriebsrat": ["Laut Kündigungsschreiben: Betriebsrat wurde vorher angehört"]},
            {"betriebsrat"},
            set(),
        ),
        ({"kuendigungsart": ["fristlos"]}, {"ausserordentlich"}, set()),
        ({"vertragsart": ["unbefristet, Vollzeit"]}, set(), {"befristung"}),
        ({"vertragsart": ["befristet bis 30.06.2027"]}, {"befristung"}, set()),
        ({"vertragsart": ["unbefristet, noch in der Probezeit"]}, {"wartezeit"}, set()),
        ({"vertragsart": ["Probezeit bis 31.12.2026"]}, {"wartezeit"}, set()),
        # demo report: a Probezeit that is over is no reason to examine the waiting period
        ({"vertragsart": ["unbefristet, Probezeit längst vorbei"]}, set(), {"wartezeit"}),
        ({"vertragsart": ["Vollzeit, Probezeit abgelaufen"]}, set(), {"wartezeit"}),
        ({"vertragsart": ["Probezeit 2015 bestanden"]}, set(), {"wartezeit"}),
        ({"vertragsart": ["unbefristet, keine Probezeit vereinbart"]}, set(), {"wartezeit"}),
        ({"vertragsart": ["unbefristet ohne Probezeit"]}, set(), {"wartezeit"}),
        ({"vertragsart": ["nicht mehr in der Probezeit"]}, set(), {"wartezeit"}),
        ({"vertragsart": ["seit Ende der Probezeit unbefristet"]}, set(), {"wartezeit"}),
        # demo report: the contract's Probezeit clause, but employed for years
        (
            {
                "vertragsart": ["unbefristet, Vollzeit, Probezeit von sechs Monaten"],
                "beschaeftigt_seit": ["01.03.2019"],
                "zugang_datum": ["20.11.2026"],
            },
            set(),
            {"wartezeit"},
        ),
        (  # without dates the clause still counts
            {"vertragsart": ["Probezeit von sechs Monaten"]},
            {"wartezeit"},
            set(),
        ),
        ({"sonderkuendigungsschutz": ["Ich bin schwanger (12. Woche)."]}, {"mutterschutz"}, set()),
        ({"weitere_umstaende": ["Ich bin in Elternzeit."]}, {"elternzeit"}, set()),
        ({"unterzeichner": ["Personalleiterin [PERSON_2], ohne Vollmacht"]}, {"vollmacht"}, set()),
        (
            {"unterzeichner": ["Geschäftsführer [PERSON_2]"]},
            set(),
            {"vollmacht"},
        ),  # "hr" in "führer"
        ({"unterzeichner": ["HR-Abteilung"]}, {"vollmacht"}, set()),
        ({"abfindungsangebot": ["Nein."]}, set(), {"abfindung"}),
        ({"abfindungsangebot": ["0,5 Monatsgehälter pro Jahr"]}, {"abfindung"}, set()),
        ({"gruende": ["Umstrukturierung, Stelle fällt weg"]}, {"betriebsbedingt"}, set()),
        # D3 rehearsal: the reasons as the client and the letter put them
        ({"gruende": ["Neuorganisation, meine Stelle fällt weg"]}, {"betriebsbedingt"}, set()),
        (
            {"gruende": ["Dringende betriebliche Gründe, Stelle entfällt ersatzlos"]},
            {"betriebsbedingt"},
            set(),
        ),
        ({"gruende": ["Früh- und Spätschicht werden zusammengelegt"]}, {"betriebsbedingt"}, set()),
        ({"gruende": ["Wegen verspäteter Schichtübergaben"]}, set(), {"betriebsbedingt"}),
        ({"gruende": ["Man sagte, ich sei zu alt."]}, {"diskriminierung"}, set()),
        (
            {"beschaeftigt_seit": ["01.08.2026"], "zugang_datum": ["03.11.2026"]},
            {"wartezeit"},
            set(),
        ),
        (
            {"beschaeftigt_seit": ["01.04.2014"], "zugang_datum": ["03.11.2026"]},
            set(),
            {"wartezeit"},
        ),
    ],
)
def test_triggers(
    catalogue: IssueCatalogue,
    facts: dict[str, list[str]],
    expected: set[str],
    absent: set[str],
) -> None:
    keys = _keys(catalogue, facts)
    assert expected <= keys
    assert not (absent & keys)


def test_stichtag_comes_from_the_configured_fact(catalogue: IssueCatalogue) -> None:
    assert catalogue.stichtag_label == "Zugang der Kündigung"
    received = {"zugang_datum": ["03.11.2026, persönlich übergeben"]}
    assert catalogue.stichtag(received) == date(2026, 11, 3)
    assert catalogue.stichtag({}) is None
    assert catalogue.stichtag({"zugang_datum": ["weiß ich nicht mehr"]}) is None


def test_every_norm_reference_parses(catalogue: IssueCatalogue) -> None:
    assert all(n.law and n.section for i in catalogue.issues for n in i.norms)
    assert len(catalogue.issues) >= 20


def test_query_is_sealed_public_text(catalogue: IssueCatalogue, receipts: ReceiptKey) -> None:
    sealed = catalogue.query_for(catalogue.issues[0])
    assert type(sealed) is PublicLegalText
    assert receipts.verify(sealed)


async def test_case_sources_exclude_chunks_naming_case_entities(
    llm: LLMClient, receipts: ReceiptKey
) -> None:
    index = MemoryIndex()
    chunks = build_chunks(parse_gii(KSCHG_XML.encode(), GiiLaw("kschg"), GII)) + build_chunks(
        parse_neuris_decision(
            neuris_decision(tatbestand="Die Quellwind Logistik Nord GmbH kündigte der Klägerin."),
            NEURIS,
        )
    )
    retriever = Retriever(index, llm, receipts)

    async def contains(case_id: str, text: str) -> bool:
        assert case_id == "case-x"
        return "Quellwind" in text

    out = await retriever.case_sources("case-x", chunks, contains)
    assert [c.locator for c in out.excluded] == ["tatbestand"]
    assert len(out.sources) == len(chunks) - 1
    first = out.sources[0]
    assert first.label.startswith("[Q1] § 1 Abs. 1 KSchG – Sozial ungerechtfertigte Kündigungen")
    assert "(Stand 14.06.2021)" in first.label
    assert first.text.text.startswith(first.label + "\n")
    assert [s.number for s in out.sources] == list(range(1, len(out.sources) + 1))
    assert all(receipts.verify(s.text) for s in out.sources)


def test_an_issue_names_the_facts_it_needs(catalogue: IssueCatalogue) -> None:
    issues = {i.key: i for i in catalogue.issues}
    assert issues["klagefrist"].needed_facts == ("zugang_datum",)
    # trigger facts count, "*" does not; a tenure rule needs the start and the receipt date
    assert set(issues["betriebsrat"].needed_facts) == {"betriebsrat", "betriebsrat_anhoerung"}
    assert issues["mutterschutz"].needed_facts == ()
    assert {"beschaeftigt_seit", "zugang_datum"} <= set(issues["wartezeit"].needed_facts)
    assert all(i.needed_facts for i in catalogue.issues if i.always)
