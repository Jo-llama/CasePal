"""Live contract checks against the real public sources (nightly; ``pytest -m live``).

They fail when a source changes a field the adapters rely on — NeuRIS is a test-phase API and
explicitly warns that its shape may change. Few requests, well under every rate limit; responses
are parsed but not stored.

GII alone is skipped when it cannot be reached at all (connection failures after every retry):
it regularly drops connections from GitHub-hosted runners, which says nothing about its
contract. For NeuRIS and Open Legal Data, and for HTTP errors and changed fields everywhere, an
unreachable source still fails: a moved host or a broken certificate must show.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import date
from typing import Any
from urllib.parse import urlparse

import pytest

from casepal_legal.adapters.gii import parse_gii, parse_toc, unzip_single_xml
from casepal_legal.adapters.neuris import NeurisAdapter, parse_neuris_decision
from casepal_legal.adapters.oldp import PAGE_SIZE, parse_oldp_case
from casepal_legal.config import GiiLaw, NeurisConfig
from casepal_legal.http import CachedResponse, PoliteClient, SourceUnavailable
from casepal_legal.model import build_chunks

pytestmark = pytest.mark.live

GII = "https://www.gesetze-im-internet.de"
NEURIS = "https://testphase.rechtsinformationen.bund.de/v1"
OLDP = "https://de.openlegaldata.io/api"


_SKIP_WHEN_UNREACHABLE = frozenset({urlparse(GII).hostname})


class _LiveClient(PoliteClient):
    """Skips the GII check when GII is unreachable; every other failure still counts."""

    async def get(
        self, url: str, *, params: Mapping[str, str | int] | None = None, max_age: float = 0
    ) -> CachedResponse:
        try:
            return await super().get(url, params=params, max_age=max_age)
        except SourceUnavailable as exc:
            host = urlparse(url).hostname
            if exc.reason == "transport_error" and host in _SKIP_WHEN_UNREACHABLE:
                pytest.skip(f"source unreachable: {host}")
            raise


@pytest.fixture
async def live() -> AsyncIterator[PoliteClient]:
    client = _LiveClient("live", per_minute=20)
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
    async def cases(date_after: str, page_size: int) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "court__jurisdiction": "Arbeitsgerichtsbarkeit",
            "date_after": date_after,
            "page_size": page_size,
        }
        listing = (await live.get(f"{OLDP}/cases/", params=params)).json()
        assert isinstance(listing, dict)
        return listing

    # The adapter's crawl rests on two things the API must honour: the date_after filter (a
    # newest-first list would pass a mere date check, so the count must drop to zero) and
    # large pages. It relies on no order of updated_date.
    assert (await cases("2999-01-01", 1))["count"] == 0
    listing = await cases("2020-01-01", PAGE_SIZE)
    assert {"count", "next", "results"} <= set(listing)
    results = listing["results"]
    assert listing["count"] > PAGE_SIZE
    assert len(results) == PAGE_SIZE
    assert all(r.get("date") and r["date"] >= "2020-01-01" for r in results)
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


async def test_neuris_serves_no_statute_history_yet(live: PoliteClient) -> None:
    """Watch for older statute versions in NeuRIS (ADR-0024, option 3).

    In December 2026 NeuRIS returns only the current version of a law, even for a coverage range
    of years. When this check fails, it has started to serve history: the index could then be
    filled backwards from it instead of only keeping versions from the day it first saw them.
    """
    found = (
        await live.get(
            f"{NEURIS}/legislation",
            params={
                "eli": "eli/bund/bgbl-1/1951/s499",  # KSchG
                "temporalCoverageFrom": "2010-01-01",
                "temporalCoverageTo": date.today().isoformat(),
                "size": 50,
            },
        )
    ).json()
    assert isinstance(found, dict)
    versions = {m["item"]["legislationIdentifier"] for m in found["member"]}
    assert versions, "the KSchG is no longer found by its work ELI"
    assert len(versions) == 1, "NeuRIS now returns older KSchG versions: see ADR-0024, option 3"
