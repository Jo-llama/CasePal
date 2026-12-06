from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fakes import OLDP, FakeSources, oldp_detail, oldp_item

from casepal_legal.adapters.base import ParseError
from casepal_legal.adapters.oldp import PAGE_SIZE, OldpAdapter, parse_oldp_case
from casepal_legal.config import OldpConfig
from casepal_legal.http import DiskCache, PoliteClient
from casepal_legal.model import Kind, SourceId
from conftest import NoSleep

ATTRIBUTION = "Quelle: Open Legal Data (de.openlegaldata.io), ODbL v1.0."


def test_case_sections_metadata_and_attribution() -> None:
    doc = parse_oldp_case(oldp_detail(oldp_item(4711, "2025-03-10T08:00:00Z")), ATTRIBUTION)
    assert doc.key == "oldp:4711"
    assert doc.source is SourceId.OLDP
    assert doc.kind is Kind.DECISION
    assert doc.court == "Landesarbeitsgericht Musterstadt"
    assert doc.decision_date == date(2025, 3, 4)
    assert doc.ecli is None  # the API sends "" when there is none
    assert doc.attribution == ATTRIBUTION
    assert "ODbL" in doc.licence
    assert [(c.locator, c.heading) for c in doc.chunks] == [
        ("tenor", "Tenor"),
        ("tatbestand", "Tatbestand"),
        ("entscheidungsgrunde", "Entscheidungsgründe"),
    ]
    assert "§ 1 Abs. 2 KSchG" in doc.chunks[2].text  # entities decoded
    assert doc.url == "https://de.openlegaldata.io/case/lag-synthetisch-4711"


def test_case_without_content_is_rejected() -> None:
    item = oldp_detail(oldp_item(1, "2025-01-01T00:00:00Z")) | {"content": ""}
    with pytest.raises(ParseError):
        parse_oldp_case(item, ATTRIBUTION)


async def test_lists_newest_first_skips_federal_and_neuris_and_sends_token(
    fake: FakeSources, oldp_config: OldpConfig
) -> None:
    items = [
        oldp_item(3, "2025-03-03T00:00:00Z"),
        oldp_item(2, "2025-03-02T00:00:00Z", level="Bundesgericht"),
        oldp_item(
            5,
            "2025-03-01T12:00:00Z",
            source_url="https://testphase.rechtsinformationen.bund.de/v1/rechtsprechung/X.html",
        ),
        oldp_item(1, "2025-03-01T00:00:00Z"),
        oldp_item(9, "2025-02-01T00:00:00Z", decided="2009-12-31"),  # before date_from
    ]
    fake.oldp_pages = [items[:2], items[2:]]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    client = PoliteClient(
        "oldp",
        per_minute=60_000,
        transport=fake.transport(),
        headers={"Authorization": "Token test-token"},
    )
    adapter = OldpAdapter(client, oldp_config)
    docs = [d async for d in adapter.documents()]
    await client.aclose()
    assert [d.key for d in docs] == ["oldp:3", "oldp:1"]
    assert adapter.watermark == "2025-03-03T00:00:00Z"
    listing = [r for r in fake.requests if r.url.path == "/api/cases/"]
    params = listing[0].url.params
    assert params["court__jurisdiction"] == "Arbeitsgerichtsbarkeit"
    assert params["date_after"] == oldp_config.date_from.isoformat()
    assert "ordering" not in params  # the API ignores it; see test_watermark_does_not_assume_order
    assert [r.url.params["page"] for r in listing] == ["1", "2"]
    assert all(r.headers["Authorization"] == "Token test-token" for r in fake.requests)
    detail_paths = [r.url.path for r in fake.requests if r.url.path != "/api/cases/"]
    assert detail_paths == ["/api/cases/3/", "/api/cases/1/"]  # skipped items are not fetched


async def test_skips_cases_at_or_before_the_watermark(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    items = [oldp_item(3, "2025-03-03T00:00:00Z"), oldp_item(2, "2025-03-02T00:00:00Z")]
    fake.oldp_pages = [items]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    adapter = OldpAdapter(client, oldp_config)
    docs = [d async for d in adapter.documents(since="2025-03-02T00:00:00Z")]
    assert [d.key for d in docs] == ["oldp:3"]
    assert adapter.complete


async def test_watermark_does_not_assume_order(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    # The live API ignores ``ordering`` and lists by decision date, newest first, so
    # ``updated_date`` is unordered: an older update must not end the crawl early.
    items = [
        oldp_item(1, "2025-03-05T09:30:30Z", decided="2025-02-18"),
        oldp_item(2, "2025-03-05T09:30:34Z", decided="2025-02-10"),
        oldp_item(3, "2025-03-06T09:30:31Z", decided="2025-01-29"),
        oldp_item(4, "2025-01-24T09:30:42Z", decided="2025-01-07"),
    ]
    fake.oldp_pages = [items[:2], items[2:]]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    adapter = OldpAdapter(client, oldp_config)
    docs = [d async for d in adapter.documents(since="2025-03-05T09:30:32Z")]
    assert [d.key for d in docs] == ["oldp:2", "oldp:3"]
    assert adapter.watermark == "2025-03-06T09:30:31Z"
    assert adapter.complete


async def test_watermark_never_moves_back(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    items = [oldp_item(1, "2025-03-01T00:00:00Z"), oldp_item(2, "2025-02-01T00:00:00Z")]
    fake.oldp_pages = [items]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    adapter = OldpAdapter(client, oldp_config)
    docs = [d async for d in adapter.documents(since="2025-03-05T00:00:00Z")]
    assert docs == []
    assert adapter.watermark == "2025-03-05T00:00:00Z"


def test_a_full_listing_fits_the_daily_budget() -> None:
    # Every run lists all cases since date_from (about 26,000 labour-court cases in 2026-12):
    # large pages keep that near 50 requests, which the API serves (checked up to 1000).
    assert PAGE_SIZE >= 500


async def test_watermark_is_capped_at_the_crawl_start(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    # A case updated while the crawl runs may sit on a page that was already read; a watermark
    # taken from a later page must not hide it, so it never passes the start (minus skew).
    items = [
        oldp_item(1, "2025-03-05T11:59:00Z", decided="2025-02-18"),
        oldp_item(2, "2025-03-05T11:30:00Z", decided="2025-02-10"),
    ]
    fake.oldp_pages = [items]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    started = datetime(2025, 3, 5, 12, 0, tzinfo=UTC)
    adapter = OldpAdapter(client, oldp_config, now=lambda: started)
    docs = [d async for d in adapter.documents(since="2025-03-01T00:00:00Z")]
    assert [d.key for d in docs] == ["oldp:1", "oldp:2"]
    assert adapter.watermark == "2025-03-05T11:50:00Z"


async def test_a_truncated_detail_holds_the_watermark_below_it(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    items = [
        oldp_item(1, "2025-03-05T00:00:00Z", decided="2025-02-18"),
        oldp_item(2, "2025-03-03T00:00:00Z", decided="2025-02-10"),
        oldp_item(3, "2025-03-04T00:00:00Z", decided="2025-01-29"),
    ]
    fake.oldp_pages = [items]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    fake.oldp_raw_details = {"2": b'{"id": 2, "conte'}  # may succeed next time
    adapter = OldpAdapter(client, oldp_config)
    docs = [d async for d in adapter.documents(since="2025-03-01T00:00:00Z")]
    assert [d.key for d in docs] == ["oldp:1", "oldp:3"]
    assert adapter.failures == 1
    assert adapter.watermark == "2025-03-02T23:59:59Z"  # case 2 is retried by the next run


async def test_gone_or_empty_cases_do_not_hold_the_watermark(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    # A 404 (case removed) or an empty case cannot succeed until OLDP changes it, which moves its
    # updated_date past the watermark anyway; holding for them would stall every later run.
    items = [
        oldp_item(1, "2025-03-05T00:00:00Z", decided="2025-02-18"),
        oldp_item(2, "2025-03-03T00:00:00Z", decided="2025-02-10"),
        oldp_item(3, "2025-03-04T00:00:00Z", decided="2025-01-29"),
    ]
    fake.oldp_pages = [items]
    fake.oldp_details = {"1": oldp_detail(items[0]), "3": oldp_detail(items[2]) | {"content": ""}}
    adapter = OldpAdapter(client, oldp_config)
    docs = [d async for d in adapter.documents(since="2025-03-01T00:00:00Z")]
    assert [d.key for d in docs] == ["oldp:1"]
    assert adapter.failures == 2
    assert adapter.watermark == "2025-03-05T00:00:00Z"


async def test_the_detail_cache_is_not_used_for_a_case_updated_since(
    fake: FakeSources, sleeps: NoSleep, tmp_path: Path, oldp_config: OldpConfig
) -> None:
    clock = [datetime(2025, 3, 2, 12, 0, tzinfo=UTC)]
    client = PoliteClient(
        "oldp",
        per_minute=60_000,
        transport=fake.transport(),
        sleep=sleeps,
        cache=DiskCache(tmp_path),
        wall_clock=lambda: clock[0].timestamp(),
    )
    adapter = OldpAdapter(client, oldp_config, now=lambda: clock[0])
    old = [
        oldp_item(1, "2025-03-01T00:00:00Z", decided="2025-02-18"),
        oldp_item(2, "2025-03-01T00:00:00Z", decided="2025-02-10"),
    ]
    fake.oldp_pages = [old]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in old}
    assert len([d async for d in adapter.documents()]) == 2

    clock[0] = datetime(2025, 3, 3, 0, 0, tzinfo=UTC)
    updated = oldp_item(1, "2025-03-02T18:00:00Z", decided="2025-02-18")  # after the fetch
    fake.oldp_pages = [[updated, old[1]]]
    fake.oldp_details["1"] = oldp_detail(updated)
    fake.requests.clear()
    assert len([d async for d in adapter.documents()]) == 2
    await client.aclose()
    detail_paths = [r.url.path for r in fake.requests if r.url.path != "/api/cases/"]
    assert detail_paths == ["/api/cases/1/"]  # case 2 still comes from the cache


def _by_decision_date() -> list[dict[str, object]]:
    return [  # newest decision first, as the API lists them
        oldp_item(1, "2025-03-01T00:00:00Z", decided="2025-02-14"),
        oldp_item(2, "2025-03-02T00:00:00Z", decided="2025-02-13"),
        oldp_item(3, "2025-03-03T00:00:00Z", decided="2025-02-12"),
        oldp_item(4, "2025-03-15T00:00:00Z", decided="2025-02-11"),  # updated mid-series
    ]


async def test_a_capped_run_resumes_where_it_stopped(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    items = _by_decision_date()
    fake.oldp_pages = [items[:2], items[2:]]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    now = [datetime(2025, 3, 10, 0, 0, tzinfo=UTC)]
    adapter = OldpAdapter(client, replace(oldp_config, max_documents=2), now=lambda: now[0])

    adapter.resume_from(None)
    first = [d.key async for d in adapter.documents()]
    assert first == ["oldp:1", "oldp:2"]
    assert not adapter.complete
    cursor = adapter.resume_cursor
    assert cursor is not None

    now[0] = datetime(2025, 3, 20, 0, 0, tzinfo=UTC)
    adapter.resume_from(cursor)
    second = [d.key async for d in adapter.documents()]
    listing = [r for r in fake.requests if r.url.path == "/api/cases/"]
    assert listing[-1].url.params["date_before"] == "2025-02-12"
    assert second == ["oldp:3", "oldp:4"]
    assert adapter.complete
    assert adapter.resume_cursor is None
    # The first night read case 4's page before its update could land on an earlier page: the
    # watermark stays below the start of the whole series, not of the last night.
    assert adapter.watermark == "2025-03-09T23:50:00Z"


async def test_more_cases_on_one_date_than_the_cap_still_finish(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    items = [oldp_item(i, f"2025-03-0{i}T00:00:00Z", decided="2025-02-12") for i in (1, 2, 3)]
    fake.oldp_pages = [items]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    adapter = OldpAdapter(client, replace(oldp_config, max_documents=1))
    adapter.resume_from(None)
    assert [d.key async for d in adapter.documents()] == ["oldp:1"]
    adapter.resume_from(adapter.resume_cursor)
    assert [d.key async for d in adapter.documents()] == ["oldp:1", "oldp:2", "oldp:3"]
    assert adapter.complete


async def test_no_cursor_when_the_listing_is_not_in_decision_date_order(
    fake: FakeSources, client: PoliteClient, oldp_config: OldpConfig
) -> None:
    items = _by_decision_date()
    fake.oldp_pages = [[items[1], items[0], items[2]]]
    fake.oldp_details = {str(i["id"]): oldp_detail(i) for i in items}
    adapter = OldpAdapter(client, replace(oldp_config, max_documents=2))
    adapter.resume_from(None)
    assert [d.key async for d in adapter.documents()] == ["oldp:2", "oldp:1"]
    assert not adapter.complete
    assert adapter.resume_cursor is None  # a date cursor could skip cases: start over instead


def test_base_url_is_configurable() -> None:
    assert OldpConfig().base_url == OLDP
