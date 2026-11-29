"""Gesetze im Internet: ``gii-toc.xml`` → one ``xml.zip`` per law → chunks per § / Absatz.

Format: ``<dokumente><norm><metadaten>…</metadaten><textdaten><text><Content><P>…`` (gii-norm DTD).
The first norm carries the law's metadata (abbreviation, title, Stand). Each following norm with
an ``<enbez>`` is a § or Artikel. Parsing uses defusedxml (no external entities, no DTD fetch).
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import AsyncIterator, Iterable
from dataclasses import replace
from datetime import date
from typing import Protocol
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET

from casepal_core.logging import get_logger
from casepal_legal.adapters.base import ParseError
from casepal_legal.config import GiiConfig, GiiLaw
from casepal_legal.http import PoliteClient
from casepal_legal.model import ChunkDraft, Kind, LegalDocument, SourceId
from casepal_legal.text import clean, windows

_log = get_logger("legal.gii")

LICENCE = "Amtliches Werk (§ 5 UrhG), Quelle: Gesetze im Internet (BMJ / juris)"
MAX_ZIP_BYTES = 30 * 1024 * 1024
_ABSATZ = re.compile(r"^\((\d+[a-z]?)\)\s")
_STAND_DATE = re.compile(r"v\.\s*(\d{1,2})\.(\d{1,2})\.(\d{4})")
_SECTION_NUM = re.compile(r"(\d+)\s*([a-z]*)")


class EliResolver(Protocol):
    """Looks up the work ELI for a law abbreviation (NeuRIS). Optional enrichment."""

    async def eli_for(self, abbreviation: str) -> str | None: ...


def _text_of(element: Element) -> str:
    """Flatten a GII <P> (with DL/DT/DD lists, BR, tables) into readable text."""
    parts: list[str] = []

    def walk(node: Element) -> None:
        tag = node.tag
        if tag in ("BR", "DL", "row", "tr"):
            parts.append("\n")
        if tag in ("FnR", "noindex"):  # footnote reference markers, print-only content
            return
        if node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
            if child.tag == "DT":
                parts.append(" ")
            elif child.tag in ("DD", "entry", "td"):
                parts.append("\n" if child.tag == "DD" else " ")
            if child.tail:
                parts.append(child.tail)

    walk(element)
    return clean("".join(parts))


def _version(meta: Element | None) -> tuple[date | None, str | None]:
    if meta is None:
        return None, None
    notes: dict[str, str] = {}
    for stand in meta.findall("standangabe"):
        kind = (stand.findtext("standtyp") or "").strip()
        comment = " ".join((stand.findtext("standkommentar") or "").split())
        if kind and comment:
            notes.setdefault(kind, comment)
    note = notes.get("Stand") or notes.get("Neuf")
    if not note:
        return None, None
    found = _STAND_DATE.findall(note)
    if not found:
        return None, note
    day, month, year = found[-1]
    try:
        return date(int(year), int(month), int(day)), note
    except ValueError:
        return None, note


def _sort_key(section: str) -> tuple[int, str] | None:
    match = _SECTION_NUM.search(section)
    return (int(match.group(1)), match.group(2)) if match else None


def section_allowed(section: str, ranges: Iterable[str]) -> bool:
    ranges = tuple(ranges)
    if not ranges:
        return True
    key = _sort_key(section)
    if key is None:
        return False
    for item in ranges:
        low, _, high = item.partition("-")
        lo, hi = _sort_key(low), _sort_key(high or low)
        if lo is None or hi is None:
            continue
        if lo <= key <= hi or (not high and key[0] == lo[0] and not lo[1]):
            return True
    return False


def _section_url(base_url: str, slug: str, section: str) -> str:
    s = section.replace("§", "").strip()
    if s.lower().startswith("art"):
        return f"{base_url}/{slug}/art_{re.sub(r'[^0-9a-z]', '', s.lower()[3:])}.html"
    return f"{base_url}/{slug}/__{re.sub(r'[^0-9a-z]', '', s.lower())}.html"


def _normalise_enbez(enbez: str) -> str:
    s = " ".join(enbez.split())
    s = re.sub(r"^§\s*", "§ ", s)
    return re.sub(r"^Art\s+", "Art. ", s)


def parse_gii(xml: bytes, law: GiiLaw, base_url: str) -> LegalDocument:
    try:
        root = SafeET.fromstring(xml)
    except Exception as exc:  # defusedxml raises several types
        raise ParseError("invalid_xml") from exc
    norms = root.findall("norm")
    if not norms:
        raise ParseError("no_norms")
    head = norms[0].find("metadaten")
    abbreviation = (
        (head.findtext("amtabk") or head.findtext("jurabk") or "").strip()
        if head is not None
        else ""
    )
    title = " ".join((head.findtext("langue") or "").split()) if head is not None else ""
    if not abbreviation:
        raise ParseError("no_abbreviation")
    version_date, version_note = _version(head)

    chunks: list[ChunkDraft] = []
    for norm in norms[1:]:
        meta = norm.find("metadaten")
        enbez = meta.findtext("enbez") if meta is not None else None
        if meta is None or not enbez or not enbez.strip():
            continue  # structure headings, preamble
        section = _normalise_enbez(enbez)
        if not section_allowed(section, law.sections):
            continue
        heading = " ".join((meta.findtext("titel") or "").split()) or None
        content = norm.find("textdaten/text/Content")
        paragraphs = [_text_of(p) for p in content.findall("P")] if content is not None else []
        paragraphs = [p for p in paragraphs if p]
        if not paragraphs:
            paragraphs = ["(weggefallen)"] if heading is None else [heading]
        url = _section_url(base_url, law.slug, section)
        numbered = [(_ABSATZ.match(p), p) for p in paragraphs]
        if len(paragraphs) > 1 and all(m is not None for m, _ in numbered):
            units = [(m.group(1), p) for m, p in numbered if m is not None]
        else:
            units = [(None, "\n".join(paragraphs))]
        for absatz, text in units:
            locator = f"{section} Abs. {absatz}" if absatz else section
            citation = f"{locator} {abbreviation}"
            parts = windows(text, 3000)
            for i, part in enumerate(parts, start=1):
                chunks.append(
                    ChunkDraft(
                        locator=locator if len(parts) == 1 else f"{locator} #{i}",
                        citation=citation,
                        text=part,
                        heading=heading,
                        section=section,
                        paragraph=absatz,
                        url=url,
                    )
                )
    if not chunks:
        raise ParseError("no_sections")
    return LegalDocument(
        key=f"gii:{law.slug}",
        source=SourceId.GII,
        kind=Kind.STATUTE,
        title=title or abbreviation,
        url=f"{base_url}/{law.slug}/",
        licence=LICENCE,
        area=law.area,
        law=abbreviation,
        version_date=version_date,
        version_note=version_note,
        chunks=tuple(chunks),
    )


def parse_toc(xml: bytes) -> dict[str, str]:
    """slug → https link to xml.zip"""
    root = SafeET.fromstring(xml)
    out: dict[str, str] = {}
    for item in root.findall("item"):
        link = (item.findtext("link") or "").strip()
        match = re.search(r"gesetze-im-internet\.de/([^/]+)/xml\.zip$", link)
        if match:
            out[match.group(1)] = link.replace("http://", "https://", 1)
    return out


def unzip_single_xml(data: bytes) -> bytes:
    if len(data) > MAX_ZIP_BYTES:
        raise ParseError("zip_too_large")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".xml")]
            if len(names) != 1:
                raise ParseError("unexpected_zip_content")
            info = archive.getinfo(names[0])
            if info.file_size > MAX_ZIP_BYTES:
                raise ParseError("zip_too_large")
            return archive.read(info)
    except zipfile.BadZipFile as exc:
        raise ParseError("invalid_zip") from exc


class GiiAdapter:
    source = SourceId.GII

    def __init__(
        self, client: PoliteClient, config: GiiConfig, eli: EliResolver | None = None
    ) -> None:
        self._client = client
        self._config = config
        self._eli = eli
        self._failures = 0

    @property
    def available(self) -> bool:
        return bool(self._config.laws)

    @property
    def watermark(self) -> str | None:
        return None  # GII has no change feed; conditional GET + content hashes make runs cheap

    @property
    def failures(self) -> int:
        return self._failures

    async def documents(
        self, *, since: str | None = None, limit: int | None = None
    ) -> AsyncIterator[LegalDocument]:
        base = self._config.base_url.rstrip("/")
        toc = await self._client.get(f"{base}/gii-toc.xml", max_age=6 * 3600)
        links = parse_toc(toc.content)
        count = 0
        for law in self._config.laws:
            if limit is not None and count >= limit:
                return
            link = links.get(law.slug)
            if link is None:
                self._failures += 1
                _log.warning("legal.gii.law_missing", source="gii", reason="not_in_toc")
                continue
            response = await self._client.get(link)
            if response.status_code != 200:
                self._failures += 1
                continue
            try:
                doc = parse_gii(unzip_single_xml(response.content), law, base)
            except ParseError as exc:
                self._failures += 1
                _log.warning("legal.gii.parse_failed", source="gii", reason=exc.reason)
                continue
            if self._eli is not None and doc.law:
                doc = replace(doc, eli=await self._eli.eli_for(doc.law))
            count += 1
            yield doc
