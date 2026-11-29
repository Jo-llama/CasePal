"""Live contract checks against the real public sources (nightly; ``pytest -m live``).

They fail when a source changes a field the adapters rely on — NeuRIS is a test-phase API and
explicitly warns that its shape may change. Few requests, well under every rate limit; responses
are parsed but not stored.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date

import pytest

from casepal_legal.adapters.gii import parse_gii, parse_toc, unzip_single_xml
from casepal_legal.adapters.neuris import NeurisAdapter, parse_neuris_decision
from casepal_legal.adapters.oldp import parse_oldp_case
from casepal_legal.config import GiiLaw, NeurisConfig
from casepal_legal.http import PoliteClient
from casepal_legal.model import build_chunks

pytestmark = pytest.mark.live

GII = "https://www.gesetze-im-internet.de"
NEURIS = "https://testphase.rechtsinformationen.bund.de/v1"
OLDP = "https://de.openlegaldata.io/api"


@pytest.fixture
async def live() -> AsyncIterator[PoliteClient]:
    client = PoliteClient("live", per_minute=20)
    yield client
    await client.aclose()


async def test_gii_toc_and_kschg(live: PoliteClient) -> None:
    links = parse_toc((await live.get(f"{GII}/gii-toc.xml")).content)
    for slug in ("kschg", "bgb", "tzbfg", "betrvg", "arbgg", "sgb_9_2018", "muschg_2018"):
        assert slug in links, slug
    doc = parse_gii(
        unzip_single_xml((await live.get(links["kschg"])).content), GiiLaw("kschg"), GII
    )
    assert doc.law == "KSchG"
    assert doc.version_date is not None
    citations = {c.citation for c in doc.chunks}
    assert {"§ 4 KSchG", "§ 1 Abs. 2 KSchG", "§ 23 Abs. 1 KSchG"} <= citations


async def test_neuris_search_detail_and_eli(live: PoliteClient) -> None:
    search = (
        await live.get(
            f"{NEURIS}/rechtsprechung",
            params={"court": "BAG", "searchTerm": "Klagefrist", "size": 2, "pageIndex": 0},
        )
    ).json()
    assert isinstance(search, dict)
    assert isinstance(search["totalItems"], int)
    assert search["member"]
    item = search["member"][0]["item"]
    for field in ("documentNumber", "decisionDate", "fileNumbers", "courtName"):
        assert field in item, field
    detail = (await live.get(f"{NEURIS}/rechtsprechung/{item['documentNumber']}")).json()
    assert isinstance(detail, dict)
    for field in ("dokumentNummer", "gericht", "dokumenttyp", "datum", "aktenzeichenListe"):
        assert field in detail, field
    doc = parse_neuris_decision(detail, NEURIS)
    assert doc.court == "BAG"
    assert doc.chunks
    assert doc.decision_date
    eli = await NeurisAdapter(live, NeurisConfig(base_url=NEURIS)).eli_for("KSchG")
    assert eli is not None
    assert eli.startswith("eli/bund/")


async def test_oldp_list_and_detail(live: PoliteClient) -> None:
    listing = (
        await live.get(
            f"{OLDP}/cases/",
            params={
                "court__jurisdiction": "Arbeitsgerichtsbarkeit",
                "ordering": "-updated_date",
                "page_size": 3,
            },
        )
    ).json()
    assert isinstance(listing, dict)
    assert {"count", "next", "results"} <= set(listing)
    results = listing["results"]
    updated = [r["updated_date"] for r in results]
    assert updated == sorted(updated, reverse=True)  # ordering is honoured
    for field in ("id", "court", "file_number", "date", "updated_date", "type", "ecli"):
        assert field in results[0], field
    assert results[0]["court"]["jurisdiction"] == "Arbeitsgerichtsbarkeit"
    detail = (await live.get(f"{OLDP}/cases/{results[0]['id']}/")).json()
    assert isinstance(detail, dict)
    assert isinstance(detail["content"], str)
    doc = parse_oldp_case(detail, "Quelle: Open Legal Data, ODbL v1.0")
    assert build_chunks(doc)
    assert doc.decision_date
    assert doc.decision_date <= date.today()
