"""Leak interceptor: records every string that would be sent to the model.

``RecordingBackend`` wraps any backend at the wire level. ``find_leaks`` checks the recording
against planted values with normalisation, so near-misses are caught too:

* case and Unicode forms are folded; umlauts are matched both transliterated (ü → ue) and
  stripped (ü → u), ß → ss;
* identifier-like values (four or more digits, e.g. IBAN, phone, Steuer-ID) are also matched with
  all spaces and punctuation removed;
* multi-word values (names, companies) are also matched word by word for words of length ≥ 4,
  on word boundaries.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from casepal_core.pii import GENERIC_ORG_WORDS
from casepal_llm.backends.base import (
    Backend,
    WireChunk,
    WireEmbeddingRequest,
    WireRequest,
    WireResponse,
)

_TRANSLIT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_WS = re.compile(r"\s+")
# Parts of company names that are not identifying on their own.
# Words that do not identify anyone on their own (legal forms, generic company-name words such
# as "Logistik"). A planted company name still counts as leaked if its distinctive word appears.
_GENERIC_WORDS = {
    "gmbh",
    "mbh",
    "gmbh & co. kg",
    "kg",
    "ohg",
    "ag",
    "se",
    "e.k.",
    "ug",
    "haftungsbeschraenkt",
    *GENERIC_ORG_WORDS,
}


def _strip_marks(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalised_forms(text: str) -> set[str]:
    """All folded forms of ``text`` (transliterated and diacritic-stripped)."""
    base = unicodedata.normalize("NFKC", text).casefold()
    forms = {base.translate(_TRANSLIT), _strip_marks(base.replace("ß", "ss"))}
    return {_WS.sub(" ", f).strip() for f in forms}


def _compact(form: str) -> str:
    return _NON_ALNUM.sub("", form)


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _strings(v)


@dataclass(frozen=True, slots=True)
class Leak:
    planted: str
    matched_form: str
    purpose: str


@dataclass(frozen=True, slots=True)
class _Recorded:
    purpose: str
    text: str


@dataclass
class RecordingBackend:
    inner: Backend
    records: list[_Recorded] = field(default_factory=list)

    @property
    def name(self) -> str:
        return f"recording:{self.inner.name}"

    def _record_request(self, request: WireRequest) -> None:
        text = "\n".join(_strings(request.messages)) + "\n" + "\n".join(_strings(request.tools))
        self.records.append(_Recorded(request.purpose, text))

    async def complete(self, request: WireRequest) -> WireResponse:
        self._record_request(request)
        return await self.inner.complete(request)

    async def stream(self, request: WireRequest) -> AsyncIterator[WireChunk]:
        self._record_request(request)
        async for chunk in self.inner.stream(request):
            yield chunk

    async def embed(self, request: WireEmbeddingRequest) -> Sequence[Sequence[float]]:
        self.records.append(_Recorded("embedding", "\n".join(request.inputs)))
        return await self.inner.embed(request)

    @property
    def request_count(self) -> int:
        return len(self.records)

    def find_leaks(self, planted: Iterable[str]) -> list[Leak]:
        return find_leaks(((r.purpose, r.text) for r in self.records), planted)

    def assert_no_leaks(self, planted: Iterable[str]) -> None:
        leaks = self.find_leaks(planted)
        if leaks:
            # The message names the planted (synthetic) values so the failing test is actionable.
            details = "; ".join(f"{leak.planted!r} in {leak.purpose}" for leak in leaks)
            raise AssertionError(f"{len(leaks)} planted value(s) reached the model: {details}")


def _needles(value: str) -> list[tuple[str, bool]]:
    """(needle, compact) pairs; compact needles are matched against compacted text."""
    needles: list[tuple[str, bool]] = []
    for form in normalised_forms(value):
        needles.append((form, False))
        digits = "".join(c for c in form if c.isdigit())
        if len(digits) >= 4:
            needles.append((_compact(form), True))
        if len(digits) >= 9:
            # Catches reformatting such as +49 151 … vs 0151 …: the trailing digits must not appear.
            needles.append((digits[-8:], True))
        words = [w for w in re.split(r"[\s,/-]+", form) if w]
        if len(words) > 1:
            for word in words:
                w = word.strip(".-")
                if len(w) >= 4 and w not in _GENERIC_WORDS:
                    needles.append((w, False))
    return needles


_GENERATED_LOG_KEYS = {"timestamp", "request_id", "duration_ms", "template_hash"}
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$|^[0-9a-f]{32}$")


def log_content(jsonl: str) -> str:
    """The parts of JSON-lines logs that could carry data, for leak checks.

    Drops machine-generated values (timestamps, request IDs, durations, UUIDs): with separators
    stripped, a timestamp like ``13:21:07.9`` would otherwise "contain" a planted postcode 21079.
    Unparseable lines are kept whole.
    """
    import json

    kept: list[str] = []
    for line in jsonl.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            kept.append(line)
            continue
        if not isinstance(record, dict):
            kept.append(line)
            continue
        for key, value in record.items():
            if key in _GENERATED_LOG_KEYS or (isinstance(value, str) and _UUID.match(value)):
                continue
            kept.append(f"{key}={value}")
    return "\n".join(kept)


def find_leaks(recorded: Iterable[tuple[str, str]], planted: Iterable[str]) -> list[Leak]:
    planted_list = [p for p in planted if p.strip()]
    prepared = [(p, _needles(p)) for p in planted_list]
    leaks: list[Leak] = []
    for purpose, text in recorded:
        forms = normalised_forms(text)
        compacts = {_compact(f) for f in forms}
        for value, needles in prepared:
            for needle, compact in needles:
                if compact:
                    hit = any(needle in c for c in compacts)
                else:
                    pattern = re.compile(rf"(?<![0-9a-z]){re.escape(needle)}(?![0-9a-z])")
                    hit = any(pattern.search(f) for f in forms)
                if hit:
                    leaks.append(Leak(value, needle, purpose))
                    break
    return leaks
