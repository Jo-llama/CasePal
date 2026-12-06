"""Open Legal Data: decisions of lower and state labour courts.

Contract (OpenAPI 2.0 at ``/api/schema.json``, checked 2026-11-24):

* ``GET /api/cases/?court__jurisdiction=&date_after=&page=&page_size=`` →
  ``{count, next, previous, results: [{id, slug, court: {name, jurisdiction, level_of_appeal},
  file_number, date, created_date, updated_date, type, ecli, source_url}]}``
* The API ignores ``ordering`` and the ``updated_date`` filters (checked 2026-12-06): it lists by
  decision date, newest first, so ``updated_date`` arrives unordered. The crawl is bounded by
  ``date_after`` and every item is compared with the watermark; it never stops on an older one.
* ``GET /api/cases/{id}/`` → the same plus ``content`` (Legal HTML, sections as ``<h2>``).
* Auth: ``Authorization: Token <token>``; 429 with ``Retry-After`` when over budget.

Licence: the database is under ODbL v1.0 — every chunk carries the attribution text.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from casepal_core.logging import get_logger
from casepal_legal.adapters.base import ParseError
from casepal_legal.adapters.neuris import decision_citation
from casepal_legal.config import OldpConfig
from casepal_legal.http import PoliteClient
from casepal_legal.model import ChunkDraft, Kind, LegalDocument, SourceId
from casepal_legal.text import html_to_text, windows

_log = get_logger("legal.oldp")

LICENCE = "ODbL-1.0 (Datenbank Open Legal Data); Entscheidungen: amtliche Werke (§ 5 UrhG)"
# Every run lists all cases since date_from (the list is not in update order), so pages are
# large: about 26,000 labour-court cases since 2010 are some 50 requests (checked 2026-12-06).
PAGE_SIZE = 500
DETAIL_MAX_AGE = 7 * 24 * 3600
# The watermark never passes the crawl start minus this margin: a case updated while the crawl
# runs (on a page already read) or under clock skew is picked up again by the next run.
WATERMARK_SKEW = timedelta(minutes=10)
_H2 = re.compile(r"<h2[^>]*>(.*?)</h2>", re.IGNORECASE | re.DOTALL)


def _slug(heading: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", heading).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_.casefold()).strip("-") or "text"


def _sections(html: str) -> list[tuple[str | None, str]]:
    """Split Legal HTML into (heading, text) by <h2>; text before the first heading has none."""
    out: list[tuple[str | None, str]] = []
    matches = list(_H2.finditer(html))
    first = matches[0].start() if matches else len(html)
    lead = html_to_text(html[:first])
    if lead:
        out.append((None, lead))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(html)
        heading = html_to_text(match.group(1)) or None
        body = html_to_text(html[match.end() : end])
        if body:
            out.append((heading, body))
    return out


def parse_oldp_case(data: Mapping[str, Any], attribution: str) -> LegalDocument:
    case_id = str(data.get("id") or "").strip()
    if not case_id.isdigit():
        raise ParseError("no_id")
    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ParseError("no_content")
    raw_court = data.get("court")
    court_data: Mapping[str, Any] = raw_court if isinstance(raw_court, dict) else {}
    court = str(court_data.get("name") or "").strip() or None
    kind = str(data.get("type") or "").strip() or None
    try:
        when = date.fromisoformat(str(data["date"])) if data.get("date") else None
    except ValueError:
        when = None
    file_number = str(data.get("file_number") or "").strip() or None
    citation = decision_citation(court, kind, when, file_number)

    chunks: list[ChunkDraft] = []
    used: dict[str, int] = {}
    for heading, body in _sections(content):
        base = _slug(heading) if heading else "text"
        used[base] = used.get(base, 0) + 1
        if used[base] > 1:
            base = f"{base}-{used[base]}"
        parts = windows(body, 1800)
        for i, part in enumerate(parts, start=1):
            locator = base if len(parts) == 1 else f"{base}#{i}"
            chunks.append(
                ChunkDraft(locator=locator, citation=citation, text=part, heading=heading)
            )
    if not chunks:
        raise ParseError("no_text_sections")
    ecli = str(data.get("ecli") or "").strip() or None
    slug = str(data.get("slug") or "").strip()
    return LegalDocument(
        key=f"oldp:{case_id}",
        source=SourceId.OLDP,
        kind=Kind.DECISION,
        title=citation,
        url=f"https://de.openlegaldata.io/case/{slug}" if slug else str(data.get("source_url")),
        licence=LICENCE,
        ecli=ecli,
        court=court,
        decision_type=kind,
        file_numbers=(file_number,) if file_number else (),
        decision_date=when,
        attribution=attribution,
        chunks=tuple(chunks),
    )


class OldpAdapter:
    source = SourceId.OLDP

    def __init__(
        self,
        client: PoliteClient,
        config: OldpConfig,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._config = config
        self._now = now
        self._base = config.base_url.rstrip("/")
        self._watermark: str | None = None
        self._failures = 0
        self._complete = True

    @property
    def available(self) -> bool:
        return bool(self._config.jurisdiction)

    @property
    def watermark(self) -> str | None:
        return self._watermark

    @property
    def failures(self) -> int:
        return self._failures

    @property
    def complete(self) -> bool:
        """False when the last run stopped at the document cap (watermark is not advanced)."""
        return self._complete

    def _wanted(self, item: Mapping[str, Any]) -> bool:
        raw_court = item.get("court")
        court: Mapping[str, Any] = raw_court if isinstance(raw_court, dict) else {}
        if court.get("level_of_appeal") in self._config.exclude_levels:
            return False
        host = urlparse(str(item.get("source_url") or "")).hostname or ""
        if any(host == h or host.endswith("." + h) for h in self._config.skip_source_hosts):
            return False
        try:
            return date.fromisoformat(str(item.get("date"))) >= self._config.date_from
        except ValueError:
            return False

    async def documents(
        self, *, since: str | None = None, limit: int | None = None
    ) -> AsyncIterator[LegalDocument]:
        cap = min(limit, self._config.max_documents) if limit else self._config.max_documents
        self._complete = True
        self._watermark = since  # never moves back, even if the newest-updated case disappears
        ceiling = (self._now() - WATERMARK_SKEW).strftime("%Y-%m-%dT%H:%M:%SZ")
        yielded = 0
        page = 1
        while True:
            response = await self._client.get(
                f"{self._base}/cases/",
                params={
                    "court__jurisdiction": self._config.jurisdiction,
                    "date_after": self._config.date_from.isoformat(),
                    "page": page,
                    "page_size": PAGE_SIZE,
                },
            )
            raw = response.json() if response.status_code == 200 else {}
            data: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
            results = data.get("results")
            if not results:
                return
            for item in results:
                if not isinstance(item, dict):
                    continue
                updated = str(item.get("updated_date") or "")
                mark = min(updated, ceiling) if updated else ""
                if mark and (self._watermark is None or mark > self._watermark):
                    self._watermark = mark
                if since and updated and updated <= since:
                    continue  # unchanged since the last run; the list is not in update order
                if not self._wanted(item):
                    continue
                doc = await self._case(str(item.get("id")))
                if doc is not None:
                    yield doc
                    yielded += 1
                    if yielded >= cap:
                        self._complete = False
                        return
            if not data.get("next"):
                return
            page += 1

    async def _case(self, case_id: str) -> LegalDocument | None:
        if not case_id.isdigit():
            self._failures += 1
            return None
        response = await self._client.get(f"{self._base}/cases/{case_id}/", max_age=DETAIL_MAX_AGE)
        if response.status_code != 200:
            self._failures += 1
            return None
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ParseError("not_an_object")
            return parse_oldp_case(data, self._config.attribution)
        except (ParseError, ValueError) as exc:
            self._failures += 1
            reason = exc.reason if isinstance(exc, ParseError) else "invalid_json"
            _log.warning("legal.oldp.parse_failed", source="oldp", reason=reason)
            return None
