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

import json
import re
import unicodedata
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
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
        self._resume: _Cursor | None = None
        self._cursor: str | None = None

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

    @property
    def resume_cursor(self) -> str | None:
        """Where a run that stopped at the cap goes on (None: complete, or start over)."""
        return self._cursor

    def resume_from(self, cursor: str | None) -> None:
        """Go on from a stored cursor in the next run (None: from the newest decision)."""
        self._resume = _Cursor.parse(cursor, self._now)
        if cursor and self._resume is None:
            _log.warning("legal.oldp.cursor_invalid", source="oldp", reason="unparseable")

    async def documents(
        self, *, since: str | None = None, limit: int | None = None
    ) -> AsyncIterator[LegalDocument]:
        cap = min(limit, self._config.max_documents) if limit else self._config.max_documents
        resume, self._resume = self._resume, None
        self._complete = True
        self._cursor = None
        self._failures = 0
        # A series of capped runs counts as one crawl: the watermark stays below its start.
        started = resume.started if resume else self._now()
        ceiling = _stamp(started - WATERMARK_SKEW)
        seen: str | None = None  # newest updated_date seen, capped at the ceiling
        hold = resume.hold if resume else None  # oldest update that failed for a passing reason
        before = resume.before if resume else None
        ordered = True  # the cursor relies on the decision-date order; checked on every item
        last_date: str | None = None
        yielded = 0
        stop: str | None = None  # decision date of the first case left for the next run
        page = 1
        while stop is None:
            params: dict[str, str | int] = {
                "court__jurisdiction": self._config.jurisdiction,
                "date_after": self._config.date_from.isoformat(),
                "page": page,
                "page_size": PAGE_SIZE,
            }
            if before:
                params["date_before"] = before
            response = await self._client.get(f"{self._base}/cases/", params=params)
            raw = response.json() if response.status_code == 200 else {}
            data: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
            results = data.get("results")
            if not results:
                break
            for item in results:
                if not isinstance(item, dict):
                    continue
                decided = str(item.get("date") or "")
                if decided:
                    if last_date is not None and decided > last_date:
                        ordered = False
                    last_date = decided
                updated = str(item.get("updated_date") or "")
                if updated:
                    mark = min(updated, ceiling)
                    seen = mark if seen is None or mark > seen else seen
                if since and updated and updated <= since:
                    continue  # unchanged since the last run; the list is not in update order
                if not self._wanted(item):
                    continue
                counted = decided != before  # the cursor's own date is read again, uncounted
                if counted and yielded >= cap:
                    self._complete = False
                    stop = decided
                    break
                doc, retry = await self._case(str(item.get("id")), updated)
                if retry and _parse_stamp(updated) and (hold is None or updated < hold):
                    hold = updated
                if doc is not None:
                    yield doc
                    yielded += counted
            if stop is None and not data.get("next"):
                break
            page += 1

        if stop is not None:
            # A date cursor would skip cases if the list were not in decision-date order.
            self._cursor = _Cursor(stop, started, hold).dump() if ordered and stop else None
            self._watermark = since
            return
        final: str | None = seen if seen is not None else since
        held = _parse_stamp(hold) if hold else None
        if held is not None and final is not None:
            final = min(final, _stamp(held - timedelta(seconds=1)))  # retried by the next run
        # never moves back, even if the newest-updated case disappears
        self._watermark = max(final, since) if final and since else final or since

    def _detail_max_age(self, updated: str) -> float:
        """A cached detail counts only if it was fetched after the case's last update."""
        when = _parse_stamp(updated)
        if when is None:
            return 0
        fresh = (self._now() - when - WATERMARK_SKEW).total_seconds()
        return max(0.0, min(float(DETAIL_MAX_AGE), fresh))

    async def _case(self, case_id: str, updated: str) -> tuple[LegalDocument | None, bool]:
        """The case, or None and whether a later run may succeed (truncated body, odd status).

        A removed case (404) or one without usable content stays failed until OLDP changes it,
        which moves its updated_date past the watermark anyway: those do not hold it back.
        """
        if not case_id.isdigit():
            self._failures += 1
            return None, False
        response = await self._client.get(
            f"{self._base}/cases/{case_id}/", max_age=self._detail_max_age(updated)
        )
        if response.status_code != 200:
            self._failures += 1
            return None, response.status_code != 404
        try:
            data = response.json()
        except ValueError:
            self._failures += 1
            _log.warning("legal.oldp.parse_failed", source="oldp", reason="invalid_json")
            return None, True
        if not isinstance(data, dict):
            self._failures += 1
            _log.warning("legal.oldp.parse_failed", source="oldp", reason="not_an_object")
            return None, True
        try:
            return parse_oldp_case(data, self._config.attribution), False
        except ParseError as exc:
            self._failures += 1
            _log.warning("legal.oldp.parse_failed", source="oldp", reason=exc.reason)
            return None, False


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_stamp(value: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class _Cursor:
    """A capped run's resume point, stored by the ingestor between runs (legal.source_state)."""

    before: str  # decision date (inclusive) the next run lists from
    started: datetime  # start of the first run of the series
    hold: str | None  # oldest update that failed for a passing reason

    def dump(self) -> str:
        return json.dumps(
            {"before": self.before, "started": _stamp(self.started), "hold": self.hold}
        )

    @classmethod
    def parse(cls, raw: str | None, now: Callable[[], datetime]) -> _Cursor | None:
        if not raw:
            return None
        try:
            data = json.loads(raw)
            before = date.fromisoformat(str(data["before"])).isoformat()
        except (ValueError, KeyError, TypeError):
            return None
        started = _parse_stamp(str(data.get("started") or "")) or now()
        hold = data.get("hold")
        return cls(before, started, hold if isinstance(hold, str) and _parse_stamp(hold) else None)
