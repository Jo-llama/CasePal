"""Loads config/generalisation.yaml and config/pii/policy.yaml (config, not code)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from casepal_core.pii import TOKEN_PATTERN, normalise


def repo_config_dir() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "config" / "generalisation.yaml").is_file():
            return parent / "config"
    return Path("/app/config")


@dataclass(frozen=True)
class Bucket:
    low: int
    high: int | None

    def label(self) -> str:
        return f"{self.low}–{self.high}" if self.high is not None else f"über {self.low - 1}"

    def contains(self, n: int) -> bool:
        return n >= self.low and (self.high is None or n <= self.high)


@dataclass(frozen=True)
class GeneralisationConfig:
    exact_up_to: int
    buckets: tuple[Bucket, ...]
    nouns: tuple[str, ...]
    date_of_birth: bool


_LAW_REF = re.compile(r"^(§§?|art\.?|artikel|abs\.?)\s*\d", re.IGNORECASE)
# A numeric date, optionally with a time ("04.12.2026 18:42", "4.12.26, 18 Uhr"). Phone
# recognisers read the digits of a date and an hour as a number; dates are kept (ADR-0003).
_DATE_TIME = re.compile(
    r"(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>\d{2}|\d{4}),?"
    r"(?:\s+\d{1,2}(?:[:.]\d{2})?(?:\s*Uhr)?)?",
    re.IGNORECASE,
)


def _is_date_time(surface: str) -> bool:
    found = _DATE_TIME.fullmatch(surface.strip())
    if found is None:
        return False
    year = int(found["y"]) + (2000 if len(found["y"]) == 2 else 0)
    try:
        date(year, int(found["m"]), int(found["d"]))
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class KeepPolicy:
    terms: frozenset[str]
    stop_words: frozenset[str] = frozenset()

    def keeps(self, surface: str) -> bool:
        """True if the span is legal vocabulary, a statute reference, a federal state, a date
        (with or without a time) or a pseudonym token (or consists only of those)."""
        stripped = TOKEN_PATTERN.sub(" ", surface)
        if _is_date_time(stripped):
            return True
        form = normalise(stripped)
        if not form:
            return True
        if form in self.terms or _LAW_REF.match(form):
            return True
        words = [w for w in re.split(r"[\s/]+", form) if w]
        # Spans made only of kept terms or German function words ("Meine", "Ich") are NER
        # errors at sentence starts, not identities.
        return all(w in self.terms or w in self.stop_words for w in words)


def load_generalisation(config_dir: Path | None = None) -> GeneralisationConfig:
    data: dict[str, Any] = yaml.safe_load(
        ((config_dir or repo_config_dir()) / "generalisation.yaml").read_text(encoding="utf-8")
    )
    hc = data["headcount"]
    return GeneralisationConfig(
        exact_up_to=int(hc["exact_up_to"]),
        buckets=tuple(Bucket(int(lo), None if hi is None else int(hi)) for lo, hi in hc["buckets"]),
        nouns=tuple(hc["nouns"]),
        date_of_birth=bool(data["date_of_birth"]["enabled"]),
    )


def load_keep_policy(config_dir: Path | None = None) -> KeepPolicy:
    data: dict[str, Any] = yaml.safe_load(
        ((config_dir or repo_config_dir()) / "pii" / "policy.yaml").read_text(encoding="utf-8")
    )
    terms = {normalise(t) for t in [*data["keep_terms"], *data["keep_locations"]]}
    # Also each word of multi-word terms ("agentur für arbeit")
    terms |= {w for t in list(terms) for w in t.split()} - {"fuer", "der", "die", "das"}
    from spacy.lang.de.stop_words import STOP_WORDS

    return KeepPolicy(frozenset(terms), frozenset(normalise(w) for w in STOP_WORDS))
