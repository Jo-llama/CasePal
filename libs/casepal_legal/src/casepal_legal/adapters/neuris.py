"""NeuRIS (Rechtsinformationen des Bundes, test phase): federal decisions and ELI lookup.

Contract (checked against the live API on 2026-11-24, see ``tests/fixtures/neuris_*.json`` for
the shape and ``test_live_contract.py`` for the nightly check):

* ``GET /v1/rechtsprechung?searchTerm=&court=&dateFrom=&size=&pageIndex=`` → Hydra collection
  ``{totalItems, member: [{item: {documentNumber, decisionDate, fileNumbers, courtName, ...}}],
  view}``. ``view.next`` drops the filters, so pages are built here, not followed.
* ``GET /v1/rechtsprechung/{documentNumber}`` → ``{dokumentNummer, gericht, dokumenttyp, datum,
  aktenzeichenListe, ecli, leitsatz, orientierungssatz, tenor, tatbestand, entscheidungsgruende,
  gruende, normenkette, ...}`` (plain text sections).
* ``GET /v1/legislation?abbreviation=`` → ``member[].item.{abbreviation, legislationLegalForce,
  exampleOfWork.legislationIdentifier}`` (work ELI).

The API is a test phase: field names may change. Missing optional fields are tolerated; a
decision without any text section is skipped (counted as a failure).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import date, timedelta
from typing import Any

from casepal_core.logging import get_logger
from casepal_legal.adapters.base import ParseError
from casepal_legal.config import NeurisConfig
from casepal_legal.http import PoliteClient
from casepal_legal.model import ChunkDraft, Kind, LegalDocument, SourceId
from casepal_legal.text import clean, html_to_text, one_line, windows

_log = get_logger("legal.neuris")

LICENCE = "Amtliches Werk (§ 5 UrhG), Quelle: Rechtsinformationen des Bundes (NeuRIS, Testphase)"
PAGE_SIZE = 50
DETAIL_MAX_AGE = 30 * 24 * 3600  # published decisions rarely change; revalidated monthly

# (field, heading) in reading order
SECTIONS: tuple[tuple[str, str], ...] = (
    ("leitsatz", "Leitsatz"),
    ("orientierungssatz", "Orientierungssatz"),
    ("sonstigerOrientierungssatz", "Orientierungssatz"),
    ("tenor", "Tenor"),
    ("tatbestand", "Tatbestand"),
    ("entscheidungsgruende", "Entscheidungsgründe"),
    ("gruende", "Gründe"),
    ("abweichendeMeinung", "Abweichende Meinung"),
)


def _str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _german_date(value: date | None) -> str:
    return value.strftime("%d.%m.%Y") if value else "o. D."


def decision_citation(
    court: str | None, kind: str | None, when: date | None, file_number: str | None
) -> str:
    head = ", ".join(x for x in (court, f"{kind or 'Entscheidung'} vom {_german_date(when)}") if x)
    return f"{head} – {file_number}" if file_number else head


def parse_neuris_decision(data: Mapping[str, Any], base_url: str) -> LegalDocument:
    number = _str(data.get("dokumentNummer"))
    if not number:
        raise ParseError("no_document_number")
    court = _str(data.get("gericht")) or _str(data.get("courtName"))
    kind = _str(data.get("dokumenttyp"))
    try:
        when = date.fromisoformat(str(data.get("datum"))) if data.get("datum") else None
    except ValueError:
        when = None
    files = [f for f in (data.get("aktenzeichenListe") or []) if isinstance(f, str) and f.strip()]
    if not files and _str(data.get("aktenzeichen")):
        files = [str(data["aktenzeichen"]).strip()]
    citation = decision_citation(court, kind, when, files[0] if files else None)

    chunks: list[ChunkDraft] = []
    for field_name, heading in SECTIONS:
        raw = _str(data.get(field_name))
        if raw is None:
            continue
        text = html_to_text(raw) if "<" in raw else clean(raw)
        parts = windows(text, 1800)
        for i, part in enumerate(parts, start=1):
            locator = field_name if len(parts) == 1 else f"{field_name}#{i}"
            chunks.append(
                ChunkDraft(locator=locator, citation=citation, text=part, heading=heading)
            )
    if not chunks:
        raise ParseError("no_text_sections")

    site = base_url.rstrip("/").removesuffix("/v1")
    return LegalDocument(
        key=f"neuris:{number}",
        source=SourceId.NEURIS,
        kind=Kind.DECISION,
        title=one_line(_str(data.get("kurztitel")) or citation),
        url=f"{site}/v1/rechtsprechung/{number}.html",
        licence=LICENCE,
        ecli=_str(data.get("ecli")),
        court=court,
        decision_type=kind,
        file_numbers=tuple(files),
        norms=tuple(n for n in (data.get("normenkette") or []) if isinstance(n, str)),
        decision_date=when,
        chunks=tuple(chunks),
    )


class NeurisAdapter:
    source = SourceId.NEURIS

    def __init__(self, client: PoliteClient, config: NeurisConfig) -> None:
        self._client = client
        self._config = config
        self._base = config.base_url.rstrip("/")
        self._watermark: date | None = None
        self._failures = 0
        self._complete = True
        self._eli_cache: dict[str, str | None] = {}

    @property
    def available(self) -> bool:
        return bool(self._config.queries)

    @property
    def watermark(self) -> str | None:
        return self._watermark.isoformat() if self._watermark else None

    @property
    def failures(self) -> int:
        return self._failures

    @property
    def complete(self) -> bool:
        """False when the last run stopped at the document cap (watermark is not advanced)."""
        return self._complete

    def _date_from(self, since: str | None) -> date:
        start = self._config.date_from
        if since:
            rescan = date.fromisoformat(since) - timedelta(days=self._config.rescan_days)
            start = max(start, rescan)
        return start

    async def _search_page(self, query: Mapping[str, str], since: str | None, page: int) -> Any:
        params: dict[str, str | int] = {
            **query,
            "dateFrom": self._date_from(since).isoformat(),
            "size": PAGE_SIZE,
            "pageIndex": page,
        }
        response = await self._client.get(f"{self._base}/rechtsprechung", params=params)
        return response.json() if response.status_code == 200 else {}

    async def documents(
        self, *, since: str | None = None, limit: int | None = None
    ) -> AsyncIterator[LegalDocument]:
        cap = min(limit, self._config.max_documents) if limit else self._config.max_documents
        self._complete = True
        seen: set[str] = set()
        for query in self._config.queries:
            page = 0
            while len(seen) < cap:
                data = await self._search_page(query, since, page)
                members = data.get("member") if isinstance(data, dict) else None
                if not members:
                    break
                for member in members:
                    item = member.get("item") if isinstance(member, dict) else None
                    number = _str(item.get("documentNumber")) if isinstance(item, dict) else None
                    if number is None or number in seen:
                        continue
                    seen.add(number)
                    doc = await self._decision(number)
                    if doc is not None:
                        if doc.decision_date and (
                            self._watermark is None or doc.decision_date > self._watermark
                        ):
                            self._watermark = doc.decision_date
                        yield doc
                    if len(seen) >= cap:
                        self._complete = False
                        return
                total = data.get("totalItems")
                page += 1
                if not isinstance(total, int) or page * PAGE_SIZE >= total:
                    break

    async def _decision(self, number: str) -> LegalDocument | None:
        response = await self._client.get(
            f"{self._base}/rechtsprechung/{number}", max_age=DETAIL_MAX_AGE
        )
        if response.status_code != 200:
            self._failures += 1
            return None
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ParseError("not_an_object")
            return parse_neuris_decision(data, self._base)
        except (ParseError, ValueError) as exc:
            self._failures += 1
            reason = exc.reason if isinstance(exc, ParseError) else "invalid_json"
            _log.warning("legal.neuris.parse_failed", source="neuris", reason=reason)
            return None

    async def eli_for(self, abbreviation: str) -> str | None:
        """Work ELI of a law currently in force, e.g. 'KSchG' → 'eli/bund/bgbl-1/1951/s499'."""
        if abbreviation in self._eli_cache:
            return self._eli_cache[abbreviation]
        response = await self._client.get(
            f"{self._base}/legislation",
            params={"abbreviation": abbreviation, "size": 5},
            max_age=7 * 24 * 3600,
        )
        eli: str | None = None
        if response.status_code == 200:
            data = response.json()
            for member in data.get("member") or [] if isinstance(data, dict) else []:
                item = member.get("item") if isinstance(member, dict) else None
                if not isinstance(item, dict):
                    continue
                same = str(item.get("abbreviation", "")).casefold() == abbreviation.casefold()
                work = item.get("exampleOfWork")
                if same and isinstance(work, dict) and _str(work.get("legislationIdentifier")):
                    eli = str(work["legislationIdentifier"]).strip()
                    if item.get("legislationLegalForce") == "InForce":
                        break
        self._eli_cache[abbreviation] = eli
        return eli
