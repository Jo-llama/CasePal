"""Source documents and index chunks."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from enum import StrEnum


class SourceId(StrEnum):
    GII = "gii"  # Gesetze im Internet
    NEURIS = "neuris"  # Rechtsinformationen des Bundes (federal decisions)
    OLDP = "oldp"  # Open Legal Data (lower and state courts)
    EURLEX = "eurlex"  # EUR-Lex / Cellar (stub in the MVP)


class Kind(StrEnum):
    STATUTE = "statute"
    DECISION = "decision"


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    """One retrievable unit: a § / Absatz of a statute, or a section part of a decision."""

    locator: str  # unique inside the document: "§ 1 Abs. 2", "leitsatz", "gruende#3"
    citation: str  # human citation: "§ 1 Abs. 2 KSchG", "BAG, Urteil vom 26.09.2013 – 2 AZR 682/12"
    text: str
    heading: str | None = None  # "Sozial ungerechtfertigte Kündigungen", "Leitsatz"
    section: str | None = None  # statutes: "§ 1"
    paragraph: str | None = None  # statutes: "2"
    url: str | None = None  # deep link if the source has one


@dataclass(frozen=True, slots=True)
class LegalDocument:
    key: str  # "gii:kschg", "neuris:KARE600043281", "oldp:522404"
    source: SourceId
    kind: Kind
    title: str
    url: str
    licence: str
    area: str = "arbeitsrecht"
    law: str | None = None  # statutes: official abbreviation ("KSchG")
    eli: str | None = None
    ecli: str | None = None
    court: str | None = None
    decision_type: str | None = None  # "Urteil", "Beschluss"
    file_numbers: tuple[str, ...] = ()
    norms: tuple[str, ...] = ()  # decisions: cited norms ("KSchG § 4 S 1")
    decision_date: date | None = None
    version_date: date | None = None  # statutes: Stand
    version_note: str | None = None  # "Zuletzt geändert durch Art. 2 G v. 14.6.2021 I 1762"
    attribution: str | None = None  # required by the licence (ODbL for Open Legal Data)
    chunks: tuple[ChunkDraft, ...] = ()


def section_key(section: str | None) -> str | None:
    """'§ 1a' → '1a', 'Art. 3' → 'art3', '§§ 1 bis 3' → '1-3'."""
    if not section:
        return None
    s = section.casefold().replace("§", "").replace(".", "").replace(" bis ", "-")
    s = re.sub(r"\s+", "", s)
    return s.replace("artikel", "art") or None


def file_number_key(file_number: str) -> str:
    """'2 AZR 682/12' and '2 azr 682 / 12' compare equal."""
    return re.sub(r"[\s.]+", "", file_number).casefold()


def law_key(law: str | None) -> str | None:
    return re.sub(r"\s+", "", law).casefold() if law else None


@dataclass(frozen=True, slots=True)
class IndexedChunk:
    id: str
    doc_key: str
    source: str
    kind: str
    title: str
    citation: str
    locator: str
    text: str
    url: str
    licence: str
    area: str
    content_hash: str
    heading: str | None = None
    law: str | None = None
    law_key: str | None = None
    section: str | None = None
    section_key: str | None = None
    paragraph: str | None = None
    eli: str | None = None
    ecli: str | None = None
    court: str | None = None
    decision_type: str | None = None
    file_numbers: tuple[str, ...] = ()
    file_number_keys: tuple[str, ...] = ()
    norms: tuple[str, ...] = ()
    decision_date: date | None = None
    version_date: date | None = None
    version_note: str | None = None
    attribution: str | None = None
    # Statute versions (ADR-0024): the dates this text covers. None at either end is open: the
    # current version has no valid_to, the oldest stored one no valid_from.
    valid_from: date | None = None
    valid_to: date | None = None
    embedding: tuple[float, ...] | None = field(default=None, compare=False)

    @property
    def embedding_input(self) -> str:
        head = " – ".join(x for x in (self.citation, self.heading) if x)
        return f"{head}\n{self.text}"

    def with_embedding(self, vector: tuple[float, ...]) -> IndexedChunk:
        return replace(self, embedding=vector)


DATE_FIELDS = ("decision_date", "version_date", "valid_from", "valid_to")


def in_force(chunk: IndexedChunk, on: date | None) -> bool:
    """Is this the version to use on ``on``? Without a date: the current one (ADR-0024)."""
    if on is None:
        return chunk.valid_to is None
    starts = chunk.valid_from is None or chunk.valid_from <= on
    return starts and (chunk.valid_to is None or on < chunk.valid_to)


def archive_key(doc_key: str, version_date: date) -> str:
    """Document key of a superseded version: 'gii:kschg@2021-06-14'."""
    return f"{doc_key}@{version_date.isoformat()}"


def chunk_to_json(chunk: IndexedChunk) -> dict[str, object]:
    data = asdict(chunk)
    data.pop("embedding", None)
    for key in DATE_FIELDS:
        if data[key] is not None:
            data[key] = data[key].isoformat()
    for key in ("file_numbers", "file_number_keys", "norms"):
        data[key] = list(data[key])
    return data


def chunk_from_json(data: dict[str, object]) -> IndexedChunk:
    values = dict(data)
    for key in DATE_FIELDS:
        raw = values.get(key)
        values[key] = date.fromisoformat(str(raw)) if raw else None
    for key in ("file_numbers", "file_number_keys", "norms"):
        values[key] = tuple(values.get(key) or ())  # type: ignore[arg-type]
    return IndexedChunk(**values)  # type: ignore[arg-type]


def chunk_id(doc_key: str, locator: str) -> str:
    return hashlib.sha256(f"{doc_key}\x00{locator}".encode()).hexdigest()[:32]


def build_chunks(doc: LegalDocument) -> list[IndexedChunk]:
    out: list[IndexedChunk] = []
    seen: set[str] = set()
    for draft in doc.chunks:
        if draft.locator in seen:
            raise ValueError("duplicate locator in document")
        seen.add(draft.locator)
        chunk = IndexedChunk(
            id=chunk_id(doc.key, draft.locator),
            doc_key=doc.key,
            source=doc.source.value,
            kind=doc.kind.value,
            title=doc.title,
            citation=draft.citation,
            locator=draft.locator,
            text=draft.text,
            url=draft.url or doc.url,
            licence=doc.licence,
            area=doc.area,
            content_hash="",
            heading=draft.heading,
            law=doc.law,
            law_key=law_key(doc.law),
            section=draft.section,
            section_key=section_key(draft.section),
            paragraph=draft.paragraph,
            eli=doc.eli,
            ecli=doc.ecli,
            court=doc.court,
            decision_type=doc.decision_type,
            file_numbers=doc.file_numbers,
            file_number_keys=tuple(file_number_key(f) for f in doc.file_numbers),
            norms=doc.norms,
            decision_date=doc.decision_date,
            version_date=doc.version_date,
            version_note=doc.version_note,
            attribution=doc.attribution,
        )
        out.append(replace(chunk, content_hash=content_hash(chunk)))
    return out


def content_hash(chunk: IndexedChunk) -> str:
    """Hash of everything stored for a chunk except the embedding: unchanged hash → skip."""
    data = asdict(chunk)
    data.pop("embedding", None)
    data.pop("content_hash", None)
    raw = json.dumps(data, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()
