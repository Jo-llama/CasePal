"""Generalisation of quasi-identifiers (ADR-0006). Runs before detection.

Every edit is tracked, so offsets in the generalised text can be mapped back to the input text
(needed to place redaction boxes on document pages).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from casepal_pseudo.config import GeneralisationConfig

_DOB = re.compile(
    r"\b(?:geb(?:oren)?\.?(?:\s+am)?|geburtsdatum\s*:?)\s*(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})\b",
    re.IGNORECASE,
)


@dataclass
class TrackedText:
    """Text plus, for every character, the input range it came from."""

    text: str
    origin: list[tuple[int, int]] = field(default_factory=list)
    edited: list[tuple[int, int]] = field(default_factory=list)  # ranges in *input* offsets

    def __post_init__(self) -> None:
        if not self.origin:
            self.origin = [(i, i + 1) for i in range(len(self.text))]

    def sub(self, pattern: re.Pattern[str], repl: Callable[[re.Match[str]], str]) -> None:
        out: list[str] = []
        origin: list[tuple[int, int]] = []
        pos = 0
        for m in pattern.finditer(self.text):
            new = repl(m)
            if new == m.group(0):
                continue
            out.append(self.text[pos : m.start()])
            origin.extend(self.origin[pos : m.start()])
            source = self.input_range(m.start(), m.end())
            out.append(new)
            origin.extend([source] * len(new))
            self.edited.append(source)
            pos = m.end()
        out.append(self.text[pos:])
        origin.extend(self.origin[pos:])
        self.text, self.origin = "".join(out), origin

    def input_range(self, start: int, end: int) -> tuple[int, int]:
        """Input offsets covered by ``text[start:end]``."""
        if start >= end or not self.origin:
            anchor = self.origin[min(start, len(self.origin) - 1)][0] if self.origin else 0
            return anchor, anchor
        spans = self.origin[start:end]
        return min(s for s, _ in spans), max(e for _, e in spans)


@dataclass(frozen=True, slots=True)
class Generalised:
    text: str
    applied: tuple[str, ...]
    tracked: TrackedText


def _age(born: date, today: date) -> int:
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def generalise(text: str, config: GeneralisationConfig, today: date) -> Generalised:
    applied: list[str] = []
    tracked = TrackedText(text)

    if config.date_of_birth:

        def dob(m: re.Match[str]) -> str:
            try:
                born = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                return "[Geburtsdatum verallgemeinert]"
            applied.append("date_of_birth")
            return f"{_age(born, today)} Jahre alt (Geburtsdatum verallgemeinert)"

        tracked.sub(_DOB, dob)

    nouns = "|".join(re.escape(n) for n in sorted(config.nouns, key=len, reverse=True))
    headcount = re.compile(rf"\b(\d{{1,3}}(?:\.\d{{3}})+|\d+)(\s+(?:{nouns})\b)")

    def bucket(m: re.Match[str]) -> str:
        n = int(m.group(1).replace(".", ""))
        if n <= config.exact_up_to:
            return m.group(0)
        for b in config.buckets:
            if b.contains(n):
                applied.append("headcount")
                return f"{b.label()}{m.group(2)}"
        return m.group(0)

    tracked.sub(headcount, bucket)
    return Generalised(tracked.text, tuple(applied), tracked)
