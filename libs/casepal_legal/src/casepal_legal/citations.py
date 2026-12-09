"""Deterministic citation verification (ADR-0011).

Every § / Art. reference, Aktenzeichen and ECLI in model output is parsed and resolved against
the index; every quotation must be a (normalised) substring of a chunk that was given to the
model. Anything that cannot be verified is marked ``unverified`` and stays visible.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date

from casepal_legal.index.base import SearchIndex
from casepal_legal.model import IndexedChunk, file_number_key, law_key, section_key

# ---- parsing ------------------------------------------------------------------------------

_LAW = r"(?P<law>(?:SGB\s+(?:[IVX]+|\d+))|[A-ZÄÖÜ][A-Za-zÄÖÜäöüß]*[A-Z][A-Za-zÄÖÜäöüß]*)"
_SUB_WORDS = r"Abs\.|Absatz|S\.|Satz|Nr\.|Nummer|Hs\.|Halbs\.|Alt\.|Var\.|lit\.|Buchst\."
_SUB = rf"(?:\s*(?:{_SUB_WORDS})\s*[\da-z]+)"
_ONE = rf"(?P<sec>\d+[a-z]?)(?P<sub>{_SUB}*)"
_SEP = r"\s*(?:,|und|bis|sowie|oder|i\.\s?V\.\s?m\.)\s*"
_NORM = re.compile(
    rf"(?P<sym>§§?|Art\.|Artikel)\s*(?P<list>\d+[a-z]?{_SUB}*(?:{_SEP}(?:§\s*)?\d+[a-z]?{_SUB}*)*)"
    r"(?:\s*ff?\.)?"  # "§§ 307 ff. BGB": the following sections, the law still follows
    rf"(?:\s+(?:des\s+|der\s+)?{_LAW})?"
)
_LIST_ITEM = re.compile(_ONE)
_ABS = re.compile(r"(?:Abs\.|Absatz)\s*(\d+[a-z]?)")
_LEVEL = re.compile(_SUB_WORDS)
_FILE_NUMBER = re.compile(r"\b\d{1,3}\s+[A-Z][A-Za-z]{0,5}\s+\d{1,5}/\d{2}\b(?:\s*\([A-Z]\))?")
_ECLI = re.compile(r"\bECLI:[A-Z]{2}:[A-Z0-9]{1,7}:\d{4}:[A-Za-z0-9.]{1,40}\b")
_QUOTE = re.compile(r"„([^“”\"]{20,600})[“”]|»([^«]{20,600})«|\"([^\"]{20,600})\"")
# words that look like abbreviations but are not laws
_NOT_LAWS = frozenset({"AG", "GmbH", "KG", "OHG", "UG", "SE"})


@dataclass(frozen=True, slots=True)
class Citation:
    kind: str  # norm | file_number | ecli | quote
    raw: str
    start: int
    law: str | None = None
    section: str | None = None  # "§ 4", "Art. 12"
    paragraph: str | None = None
    value: str | None = None  # file number / ECLI / quoted text


def extract(text: str) -> list[Citation]:
    out: list[Citation] = []
    for m in _NORM.finditer(text):
        law = m.group("law")
        if law in _NOT_LAWS:
            law = None
        sym = "Art." if m.group("sym").startswith("Art") else "§"
        several = m.group("sym") == "§§"
        section: str | None = None
        paragraph: str | None = None
        level: str | None = None  # the last sub level named: "Abs.", "S.", …
        for item in _LIST_ITEM.finditer(m.group("list")):
            sub = item.group("sub") or ""
            if section is not None and not several and level is not None and not sub:
                # "§ 622 Abs. 1 und 2": a bare number after one § continues the level named
                # last (Abs. 2 of the same §), it is not a section of its own
                if level in ("Abs.", "Absatz"):
                    paragraph = item.group("sec")
            else:
                section = f"{sym} {item.group('sec')}"
                abs_match = _ABS.search(sub)
                paragraph = abs_match.group(1) if abs_match else None
                levels = _LEVEL.findall(sub)
                level = levels[-1] if levels else None
            out.append(
                Citation(
                    kind="norm",
                    raw=m.group(0),
                    start=m.start(),
                    law=law,
                    section=section,
                    paragraph=paragraph,
                )
            )
    for m in _FILE_NUMBER.finditer(text):
        out.append(Citation("file_number", m.group(0), m.start(), value=m.group(0)))
    for m in _ECLI.finditer(text):
        out.append(Citation("ecli", m.group(0), m.start(), value=m.group(0)))
    for m in _QUOTE.finditer(text):
        quoted = next(g for g in m.groups() if g)
        out.append(Citation("quote", m.group(0), m.start(), value=quoted))
    return sorted(out, key=lambda c: c.start)


# ---- removing decisions the model named from memory -----------------------------------------

_COURT = r"(?:BAG|BVerfG|BGH|BSG|BVerwG|EuGH|(?:LAG|ArbG)\s+[A-ZÄÖÜ][\wäöüß.-]*)"
_DATE = r"\d{1,2}\.\s?\d{1,2}\.\s?\d{4}"
_DECISION_PREFIX = (
    rf"(?:{_COURT}\s*,?\s*(?:(?:Urteil|Urt\.|Beschluss|Beschl\.)\s+)?(?:vom\s+)?"
    rf"(?:{_DATE}\s*[-–—]\s*)?)?"
)
_DECISION_SUFFIX = (
    r"(?:\s*\([A-Z]\))?(?:,?\s*Rn\.\s*\d+(?:\s*(?:,|–|-|und|bis)\s*\d+)*(?:\s*ff?\.)?)?"
)
_GONE = "\x00"
_LIST_SEP = r"(?:\s*[;,]\s*|\s+(?:und|sowie|oder)\s+)"
_GONE_AFTER_SEP = re.compile(_LIST_SEP + _GONE)
_GONE_BEFORE_SEP = re.compile(_GONE + _LIST_SEP)
_GONE_BRACKET = re.compile(r"\s*\(\s*(?:vgl\.|siehe|s\.)?\s*" + _GONE + r"\s*\)")
REMOVED_MARKER = "[ungeprüfte Entscheidung entfernt]"


def strip_decisions(text: str, values: Iterable[str]) -> tuple[str, list[str]]:
    """Take the named decisions (file numbers, ECLIs) out of ``text`` with court, date and Rn.

    Returns the text and the removed passages as written. A decision in a list or bracket goes
    with its separator; one in running text leaves a visible marker, so no sentence silently
    changes its meaning.
    """
    cores = [
        r"(?<![\w/])" + r"\s+".join(re.escape(part) for part in value.split()) + r"(?![\w/])"
        for value in sorted(set(values), key=len, reverse=True)
        if value.strip()
    ]
    if not cores:
        return text, []
    unit = re.compile(_DECISION_PREFIX + "(?:" + "|".join(cores) + ")" + _DECISION_SUFFIX)
    removed: list[str] = []

    def gone(m: re.Match[str]) -> str:
        if m.group(0) not in removed:
            removed.append(m.group(0))
        return _GONE

    out = unit.sub(gone, text)
    if not removed:
        return text, []
    while _GONE_AFTER_SEP.search(out):
        out = _GONE_AFTER_SEP.sub("", out)
    out = _GONE_BEFORE_SEP.sub("", out)
    out = _GONE_BRACKET.sub("", out)
    return out.replace(_GONE, REMOVED_MARKER), removed


# ---- verification ---------------------------------------------------------------------------


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("ß", "ss").replace("–", "-").replace("—", "-")
    text = re.sub(r"[„“”\"»«']", "", text)
    return re.sub(r"\s+", " ", text).strip(" .…")


@dataclass(frozen=True, slots=True)
class CheckedCitation:
    citation: Citation
    status: str  # verified | unverified
    reason: str  # code: found | not_in_index | law_missing | paragraph_missing | not_in_sources
    display: str
    url: str | None = None
    version_date: str | None = None
    title: str | None = None
    provided: bool = False  # was among the sources given to the model
    chunk_ids: tuple[str, ...] = field(default=())
    excerpt: str | None = None  # the source text, shortened, to show where it is cited

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.citation.kind,
            "raw": self.citation.raw,
            "display": self.display,
            "status": self.status,
            "reason": self.reason,
            "url": self.url,
            "version_date": self.version_date,
            "title": self.title,
            "provided": self.provided,
            "excerpt": self.excerpt,
            "highlight": self.citation.value if self.citation.kind == "quote" else None,
        }


EXCERPT_CHARS = 1500


def shorten(text: str, around: int | None = None) -> str:
    """At most ``EXCERPT_CHARS`` (plus ellipses), starting a little before ``around``."""
    text = text.strip()
    if len(text) <= EXCERPT_CHARS:
        return text
    start = 0 if around is None else max(0, around - EXCERPT_CHARS // 3)
    start = min(start, len(text) - EXCERPT_CHARS)
    end = start + EXCERPT_CHARS
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _excerpt(chunks: Sequence[IndexedChunk]) -> str:
    ordered = sorted(chunks, key=lambda ch: ch.locator)
    return shorten("\n".join(ch.text for ch in ordered))


def _norm_display(c: Citation) -> str:
    para = f" Abs. {c.paragraph}" if c.paragraph else ""
    return f"{c.section}{para} {c.law or '(Gesetz fehlt)'}"


class CitationVerifier:
    def __init__(self, index: SearchIndex) -> None:
        self._index = index

    async def check(
        self, text: str, provided: Sequence[IndexedChunk], *, on: date | None = None
    ) -> list[CheckedCitation]:
        """Resolve every citation; § references against the version in force on ``on``."""
        provided_ids = {c.id for c in provided}
        checked: list[CheckedCitation] = []
        seen: set[tuple[str, str]] = set()
        for c in extract(text):
            key = (c.kind, normalise(c.raw) if c.kind != "norm" else _norm_display(c))
            if key in seen:
                continue
            seen.add(key)
            if c.kind == "norm":
                checked.append(await self._norm(c, provided_ids, on))
            elif c.kind in ("file_number", "ecli"):
                checked.append(await self._decision(c, provided_ids))
            else:
                checked.append(self._quote(c, provided))
        return checked

    async def _norm(self, c: Citation, provided: set[str], on: date | None) -> CheckedCitation:
        display = _norm_display(c)
        if not c.law:
            return CheckedCitation(c, "unverified", "law_missing", display)
        chunks = await self._index.norm(law_key(c.law) or "", section_key(c.section) or "", on=on)
        if not chunks:
            return CheckedCitation(c, "unverified", "not_in_index", display)
        if c.paragraph and any(ch.paragraph for ch in chunks):
            chunks = [ch for ch in chunks if ch.paragraph == c.paragraph]
            if not chunks:
                return CheckedCitation(c, "unverified", "paragraph_missing", display)
        first = chunks[0]
        return CheckedCitation(
            c,
            "verified",
            "found",
            display,
            url=first.url,
            version_date=first.version_date.isoformat() if first.version_date else None,
            title=first.heading,
            provided=any(ch.id in provided for ch in chunks),
            chunk_ids=tuple(ch.id for ch in chunks),
            excerpt=_excerpt(chunks),
        )

    async def _decision(self, c: Citation, provided: set[str]) -> CheckedCitation:
        value = c.value or ""
        if c.kind == "file_number":
            plain = re.sub(r"\s*\([A-Z]\)$", "", value)
            chunks = await self._index.decisions(file_number_key=file_number_key(plain))
        else:
            chunks = await self._index.decisions(ecli=value)
        if not chunks:
            return CheckedCitation(c, "unverified", "not_in_index", value)
        first = chunks[0]
        return CheckedCitation(
            c,
            "verified",
            "found",
            first.citation,
            url=first.url,
            version_date=first.decision_date.isoformat() if first.decision_date else None,
            title=first.title,
            provided=any(ch.id in provided for ch in chunks),
            chunk_ids=tuple(ch.id for ch in chunks),
            excerpt=_excerpt([ch for ch in chunks if ch.doc_key == first.doc_key]),
        )

    @staticmethod
    def _quote(c: Citation, provided: Sequence[IndexedChunk]) -> CheckedCitation:
        needle = normalise(c.value or "")
        for chunk in provided:
            if needle and needle in normalise(chunk.text):
                at = chunk.text.casefold().find((c.value or "").casefold()[:40])
                return CheckedCitation(
                    c,
                    "verified",
                    "found",
                    chunk.citation,
                    url=chunk.url,
                    provided=True,
                    chunk_ids=(chunk.id,),
                    excerpt=shorten(chunk.text, at if at >= 0 else None),
                )
        return CheckedCitation(c, "unverified", "not_in_sources", (c.value or "")[:80])
