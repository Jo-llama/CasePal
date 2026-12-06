"""Fake public sources with the exact response shapes seen on 2026-11-24 (see adapter docstrings).

Statute text is abridged public law; decisions are synthetic (no real proceedings, file numbers
of the form 9xx/99 do not exist).
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

GII = "https://www.gesetze-im-internet.de"
NEURIS = "https://testphase.rechtsinformationen.bund.de/v1"
OLDP = "https://de.openlegaldata.io/api"

KSCHG_XML = """<?xml version="1.0" encoding="UTF-8" ?><!DOCTYPE dokumente SYSTEM "http://www.gesetze-im-internet.de/dtd/1.01/gii-norm.dtd">
<dokumente builddate="20260506174759" doknr="BJNR004990951">
<norm builddate="20260506174759" doknr="BJNR004990951"><metadaten><jurabk>KSchG</jurabk><amtabk>KSchG</amtabk><ausfertigung-datum manuell="ja">1951-08-10</ausfertigung-datum><langue>Kündigungsschutzgesetz</langue><standangabe checked="ja"><standtyp>Neuf</standtyp><standkommentar>Neugefasst durch Bek. v. 25.8.1969 I 1317</standkommentar></standangabe><standangabe checked="ja"><standtyp>Stand</standtyp><standkommentar>Zuletzt geändert durch Art. 2 G v. 14.6.2021 I 1762</standkommentar></standangabe></metadaten><textdaten><fussnoten><Content><P>(+++ Textnachweis Geltung ab: 30.4.1978 +++)</P></Content></fussnoten></textdaten></norm>
<norm doknr="BJNR004990951BJNG000100311"><metadaten><jurabk>KSchG</jurabk><gliederungseinheit><gliederungskennzahl>010</gliederungskennzahl><gliederungsbez>Erster Abschnitt</gliederungsbez><gliederungstitel>Allgemeiner Kündigungsschutz</gliederungstitel></gliederungseinheit></metadaten><textdaten><text format="XML"><Content><P/></Content></text></textdaten></norm>
<norm doknr="BJNR004990951BJNE000503308"><metadaten><jurabk>KSchG</jurabk><enbez>§ 1</enbez><titel format="parat">Sozial ungerechtfertigte Kündigungen</titel></metadaten><textdaten><text format="XML"><Content><P>(1) Die Kündigung des Arbeitsverhältnisses gegenüber einem Arbeitnehmer, dessen Arbeitsverhältnis in demselben Betrieb oder Unternehmen ohne Unterbrechung länger als sechs Monate bestanden hat, ist rechtsunwirksam, wenn sie sozial ungerechtfertigt ist.</P><P>(2) Sozial ungerechtfertigt ist die Kündigung, wenn sie nicht durch Gründe, die in der Person oder in dem Verhalten des Arbeitnehmers liegen, oder durch dringende betriebliche Erfordernisse, die einer Weiterbeschäftigung des Arbeitnehmers in diesem Betrieb entgegenstehen, bedingt ist.</P></Content></text></textdaten></norm>
<norm doknr="BJNR004990951BJNE000801308"><metadaten><jurabk>KSchG</jurabk><enbez>§ 4</enbez><titel format="parat">Anrufung des Arbeitsgerichts</titel></metadaten><textdaten><text format="XML"><Content><P>Will ein Arbeitnehmer geltend machen, dass eine Kündigung sozial ungerechtfertigt oder aus anderen Gründen rechtsunwirksam ist, so muss er innerhalb von drei Wochen nach Zugang der schriftlichen Kündigung Klage beim Arbeitsgericht auf Feststellung erheben, dass das Arbeitsverhältnis durch die Kündigung nicht aufgelöst ist.<FnR ID="F1"/></P></Content></text><fussnoten/></textdaten></norm>
<norm doknr="BJNR004990951BJNE002306308"><metadaten><jurabk>KSchG</jurabk><enbez>§ 23</enbez><titel format="parat">Geltungsbereich</titel></metadaten><textdaten><text format="XML"><Content><P>(1) Die Vorschriften des Ersten Abschnitts gelten nicht für Betriebe und Verwaltungen, in denen in der Regel zehn oder weniger Arbeitnehmer ausschließlich der zu ihrer Berufsbildung Beschäftigten beschäftigt werden.</P><P>(2) Bei der Feststellung der Zahl der beschäftigten Arbeitnehmer sind teilzeitbeschäftigte Arbeitnehmer<DL Font="normal" Type="arabic"><DT>1.</DT><DD Font="normal"><LA>mit einer regelmäßigen wöchentlichen Arbeitszeit von nicht mehr als 20 Stunden mit 0,5 und</LA></DD><DT>2.</DT><DD Font="normal"><LA>nicht mehr als 30 Stunden mit 0,75</LA></DD></DL>zu berücksichtigen.</P></Content></text></textdaten></norm>
</dokumente>
"""

TOC_XML = """<?xml version="1.0" encoding="UTF-8" ?><!DOCTYPE items SYSTEM "http://www.gesetze-im-internet.de/dtd/1.0/gii-toc.dtd">
<items>
<item><title>Kündigungsschutzgesetz</title><link>http://www.gesetze-im-internet.de/kschg/xml.zip</link></item>
<item><title>Bürgerliches Gesetzbuch</title><link>http://www.gesetze-im-internet.de/bgb/xml.zip</link></item>
</items>
"""


def zipped(xml: str, name: str = "BJNR004990951.xml") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, xml.encode("utf-8"))
    return buffer.getvalue()


LONG_GROUNDS = " ".join(
    f"Randnummer {i}. Die Klagefrist des § 4 Satz 1 KSchG gilt für alle Unwirksamkeitsgründe."
    for i in range(1, 60)
)


def neuris_decision(number: str = "KARE900000001", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "@type": "Rechtsprechung",
        "dokumentNummer": number,
        "ecli": "ECLI:DE:BAG:2024:150524.U.9AZR901.99.0",
        "leitsatz": "Die dreiwöchige Klagefrist beginnt mit dem Zugang der schriftlichen Kündigung.",
        "orientierungssatz": None,
        "tenor": "Die Revision der Beklagten wird zurückgewiesen.",
        "tatbestand": "Die Parteien streiten über die Wirksamkeit einer ordentlichen Kündigung.",
        "entscheidungsgruende": LONG_GROUNDS,
        "gruende": None,
        "kurztitel": "BAG, Urteil vom 15. Mai 2024 - 9 AZR 901/99",
        "datum": "2024-05-15",
        "aktenzeichen": "9 AZR 901/99",
        "aktenzeichenListe": ["9 AZR 901/99"],
        "normenkette": ["KSchG § 4 S 1", "KSchG § 7"],
        "gericht": "BAG",
        "dokumenttyp": "Urteil",
        "spruchkoerper": "9. Senat",
        "courtName": "BAG",
    }
    data.update(overrides)
    return data


def neuris_member(number: str, decided: str = "2024-05-15") -> dict[str, Any]:
    return {
        "@type": "SearchResult",
        "item": {
            "@type": "Decision",
            "documentNumber": number,
            "ecli": None,
            "decisionDate": decided,
            "fileNumbers": ["9 AZR 901/99"],
            "courtType": "BAG",
            "courtName": "BAG",
            "documentType": "Urteil",
            "@id": f"/v1/rechtsprechung/{number}",
        },
        "textMatches": [],
    }


def neuris_page(members: list[dict[str, Any]], total: int, page: int, size: int) -> dict[str, Any]:
    return {
        "@type": "hydra:Collection",
        "totalItems": total,
        "member": members,
        "view": {  # like the live API: next drops the filters
            "@type": "hydra:PartialCollectionView",
            "first": f"/v1/rechtsprechung?pageIndex=0&size={size}",
            "next": f"/v1/rechtsprechung?pageIndex={page + 1}&size={size}",
        },
    }


NEURIS_KSCHG = {
    "@type": "hydra:Collection",
    "totalItems": 1,
    "member": [
        {
            "@type": "SearchResult",
            "item": {
                "@type": "Legislation",
                "name": "Kündigungsschutzgesetz",
                "legislationIdentifier": "eli/bund/bgbl-1/1951/s499/2021-06-14/1/deu",
                "exampleOfWork": {
                    "@type": "Legislation",
                    "legislationIdentifier": "eli/bund/bgbl-1/1951/s499",
                    "legislationDate": "1951-08-10",
                },
                "abbreviation": "KSchG",
                "legislationLegalForce": "InForce",
            },
        }
    ],
}


def oldp_item(
    case_id: int,
    updated: str,
    *,
    level: str | None = None,
    source_url: str = "https://www.justiz.example/lag/entscheidung.html",
    decided: str = "2025-03-04",
) -> dict[str, Any]:
    return {
        "id": case_id,
        "slug": f"lag-synthetisch-{case_id}",
        "court": {
            "id": 794,
            "name": "Landesarbeitsgericht Musterstadt",
            "slug": "lagmuster",
            "city": None,
            "state": 12,
            "jurisdiction": "Arbeitsgerichtsbarkeit",
            "level_of_appeal": level,
        },
        "file_number": f"{case_id % 10} Sa 9{case_id % 100:02d}/99",
        "date": decided,
        "created_date": updated,
        "updated_date": updated,
        "type": "Urteil",
        "ecli": "",
        "source_url": source_url,
    }


def oldp_detail(item: dict[str, Any]) -> dict[str, Any]:
    return {
        **item,
        "id": str(item["id"]),  # the live detail endpoint returns the id as a string
        "content": (
            "<h2>Tenor</h2>\n<p>Die Berufung wird zurückgewiesen.</p>"
            "<h2>Tatbestand</h2><p>Die Parteien streiten über eine Kündigung wegen "
            "Arbeitsverweigerung.</p><h2>Entscheidungsgründe</h2><p>Die Kündigung ist "
            "unwirksam, weil vorher keine Abmahnung erteilt wurde (&sect; 1 Abs. 2 KSchG).</p>"
        ),
    }


Handler = Callable[[httpx.Request], httpx.Response]


@dataclass
class FakeSources:
    """httpx transport serving the fake sources; records every request."""

    gii_xml: dict[str, str] = field(default_factory=lambda: {"kschg": KSCHG_XML})
    neuris_docs: dict[str, dict[str, Any]] = field(default_factory=dict)
    neuris_search: Callable[[httpx.Request], dict[str, Any]] | None = None
    oldp_pages: list[list[dict[str, Any]]] = field(default_factory=list)
    oldp_details: dict[str, dict[str, Any]] = field(default_factory=dict)
    oldp_raw_details: dict[str, bytes] = field(default_factory=dict)  # e.g. a truncated body
    fail_with: int | None = None  # every request answers with this status
    requests: list[httpx.Request] = field(default_factory=list)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_with is not None:
            return httpx.Response(self.fail_with)
        url = str(request.url)
        path = request.url.path
        if url.startswith(GII):
            if path == "/gii-toc.xml":
                return httpx.Response(200, content=TOC_XML.encode())
            slug = path.strip("/").split("/")[0]
            if slug in self.gii_xml and path.endswith("/xml.zip"):
                return httpx.Response(200, content=zipped(self.gii_xml[slug]))
            return httpx.Response(404)
        if url.startswith(NEURIS):
            if path == "/v1/legislation":
                abbr = request.url.params.get("abbreviation")
                return httpx.Response(
                    200, json=NEURIS_KSCHG if abbr == "KSchG" else {"totalItems": 0, "member": []}
                )
            if path == "/v1/rechtsprechung":
                assert self.neuris_search is not None
                return httpx.Response(200, json=self.neuris_search(request))
            number = path.rsplit("/", 1)[-1]
            if number in self.neuris_docs:
                return httpx.Response(200, json=self.neuris_docs[number])
            return httpx.Response(404, json={"errors": [{"code": "not_found"}]})
        if url.startswith(OLDP):
            if path == "/api/cases/":
                page = int(request.url.params.get("page", "1"))
                # Like the API: date_before (inclusive) filters, keeping the page layout.
                before = request.url.params.get("date_before")
                pages = [
                    [i for i in p if before is None or str(i["date"]) <= before]
                    for p in self.oldp_pages
                ]
                pages = [p for p in pages if p]
                results = pages[page - 1] if page <= len(pages) else []
                more = page < len(pages)
                return httpx.Response(
                    200,
                    json={
                        "count": sum(len(p) for p in pages),
                        "next": f"{OLDP}/cases/?page={page + 1}" if more else None,
                        "previous": None,
                        "results": results,
                    },
                )
            case_id = path.strip("/").split("/")[-1]
            if case_id in self.oldp_raw_details:
                return httpx.Response(200, content=self.oldp_raw_details[case_id])
            if case_id in self.oldp_details:
                return httpx.Response(200, json=self.oldp_details[case_id])
            return httpx.Response(404)
        return httpx.Response(404)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def dumps(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode()
