"""Generalisation of quasi-identifiers (ADR-0006). Runs before detection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from casepal_pseudo.config import GeneralisationConfig

_DOB = re.compile(
    r"\b(?:geb(?:oren)?\.?(?:\s+am)?|geburtsdatum\s*:?)\s*(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Generalised:
    text: str
    applied: tuple[str, ...]


def _age(born: date, today: date) -> int:
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def generalise(text: str, config: GeneralisationConfig, today: date) -> Generalised:
    applied: list[str] = []

    if config.date_of_birth:

        def dob(m: re.Match[str]) -> str:
            try:
                born = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                return "[Geburtsdatum verallgemeinert]"
            applied.append("date_of_birth")
            return f"{_age(born, today)} Jahre alt (Geburtsdatum verallgemeinert)"

        text = _DOB.sub(dob, text)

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

    text = headcount.sub(bucket, text)
    return Generalised(text, tuple(applied))
