"""Shared PII contracts: entity types, pseudonym tokens, normalisation, surface variants.

Used by the vault (blind index) and the pseudonymiser (matching and replacement), so both
normalise in exactly the same way.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum


class EntityType(StrEnum):
    PERSON = "PERSON"
    ORGANISATION = "ORGANISATION"
    ADDRESS = "ADDRESS"
    LOCATION = "LOCATION"
    EMAIL = "EMAIL"
    PHONE = "PHONE"
    IBAN = "IBAN"
    STEUER_ID = "STEUER_ID"
    SV_NUMMER = "SV_NUMMER"
    PERSONALNUMMER = "PERSONALNUMMER"
    KFZ_KENNZEICHEN = "KFZ_KENNZEICHEN"
    AKTENZEICHEN = "AKTENZEICHEN"
    DOMAIN = "DOMAIN"
    OTHER_ID = "OTHER_ID"


class RoleLabel(StrEnum):
    MANDANT = "MANDANT"
    ARBEITGEBER = "ARBEITGEBER"
    VORGESETZTER = "VORGESETZTER"
    PERSONALABTEILUNG = "PERSONALABTEILUNG"
    KOLLEGE = "KOLLEGE"
    ZEUGE = "ZEUGE"
    BETRIEBSRAT = "BETRIEBSRAT"
    MARKE = "MARKE"
    UNBEKANNT = "UNBEKANNT"


# Token prefixes. A role-specific prefix wins over the entity-type prefix.
_ROLE_PREFIX: dict[RoleLabel, str] = {
    RoleLabel.ARBEITGEBER: "ARBEITGEBER",
    RoleLabel.VORGESETZTER: "VORGESETZTER",
    RoleLabel.PERSONALABTEILUNG: "PERSONALABTEILUNG",
    RoleLabel.BETRIEBSRAT: "BETRIEBSRAT",
    RoleLabel.MARKE: "MARKE",
}
_TYPE_PREFIX: dict[EntityType, str] = {
    EntityType.PERSON: "PERSON",
    EntityType.ORGANISATION: "ORGANISATION",
    EntityType.ADDRESS: "ADRESSE",
    EntityType.LOCATION: "ORT",
    EntityType.EMAIL: "EMAIL",
    EntityType.PHONE: "TELEFON",
    EntityType.IBAN: "IBAN",
    EntityType.STEUER_ID: "STEUER_ID",
    EntityType.SV_NUMMER: "SV_NUMMER",
    EntityType.PERSONALNUMMER: "PERSONALNUMMER",
    EntityType.KFZ_KENNZEICHEN: "KENNZEICHEN",
    EntityType.AKTENZEICHEN: "AKTENZEICHEN",
    EntityType.DOMAIN: "DOMAIN",
    EntityType.OTHER_ID: "KENNUNG",
}

TOKEN_PATTERN = re.compile(r"\[[A-Z][A-Z_]*_\d{1,4}\]")

IDENTIFIER_TYPES = frozenset(
    {
        EntityType.EMAIL,
        EntityType.PHONE,
        EntityType.IBAN,
        EntityType.STEUER_ID,
        EntityType.SV_NUMMER,
        EntityType.PERSONALNUMMER,
        EntityType.KFZ_KENNZEICHEN,
        EntityType.AKTENZEICHEN,
        EntityType.DOMAIN,
        EntityType.OTHER_ID,
    }
)


def token_prefix(entity_type: EntityType, role: RoleLabel | None) -> str:
    if role is not None and role in _ROLE_PREFIX:
        return _ROLE_PREFIX[role]
    return _TYPE_PREFIX[entity_type]


def format_token(prefix: str, number: int) -> str:
    return f"[{prefix}_{number}]"


# ---- normalisation ------------------------------------------------------------------------

_TRANSLIT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_SPACE_PUNCT = re.compile(r"[\s,;:()\"'„“”‚‘’]+")


def normalise(text: str) -> str:
    """Case-folded, transliterated (ü → ue), whitespace-collapsed form."""
    s = unicodedata.normalize("NFKC", text).casefold().translate(_TRANSLIT)
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return _SPACE_PUNCT.sub(" ", s).strip(" .-")


def compact(text: str) -> str:
    """Only ASCII letters and digits — for identifiers whose spacing varies."""
    return _NON_ALNUM.sub("", normalise(text))


def strip_genitive(form: str) -> str | None:
    """'muellers' → 'mueller' (German genitive). Returns None if nothing to strip."""
    if len(form) > 4 and form.endswith("s") and not form.endswith("ss"):
        return form[:-1]
    return None


# ---- variants -----------------------------------------------------------------------------

_PERSON_STOP = {
    "herr", "herrn", "frau", "dr", "prof", "von", "van", "de", "der", "zu", "den", "ten", "dipl",
}  # fmt: skip
# Common German words that must never become a dictionary variant on their own, even if a
# detector wrongly tagged them as part of a name ("Meine Steuer-ID" → PERSON).
COMMON_WORDS = {
    "ich", "mein", "meine", "meinen", "meinem", "meiner", "mich", "mir", "wir", "unser", "unsere",
    "sie", "ihr", "ihre", "er", "es", "der", "die", "das", "dem", "den", "des", "ein", "eine",
    "einen", "und", "oder", "aber", "mit", "bei", "von", "vom", "zum", "zur", "aus", "auf", "im",
    "in", "an", "am", "ist", "sind", "war", "hat", "habe", "hallo", "liebe", "lieber", "sehr",
    "geehrte", "geehrter", "herr", "frau", "kollege", "kollegin", "chef", "chefin", "steuer-id",
    "iban", "nummer", "telefon", "mail", "e-mail", "adresse", "personalnummer",
}  # fmt: skip
_LEGAL_FORMS = re.compile(
    r"\s*(gmbh\s*&\s*co\.?\s*kg(aa)?|gmbh|mbh|ag\s*&\s*co\.?\s*kg|ag|se|kgaa|kg|ohg|gbr|"
    r"ug\s*\(haftungsbeschraenkt\)|ug|e\.?\s?k\.?|e\.?\s?v\.?|ltd\.?|inc\.?|s\.?a\.?|sp\.?\s?z\.?\s?o\.?\s?o\.?)$"
)
# Words that are too generic to stand for an organisation on their own.
GENERIC_ORG_WORDS = {
    "deutsche", "deutschland", "german", "germany", "logistik", "service", "services", "gruppe",
    "group", "holding", "nord", "sued", "west", "ost", "mitte", "international", "consulting",
    "handel", "bau", "technik", "systems", "solutions", "verwaltung", "beteiligungs", "stadt",
    "bank", "versicherung", "klinik", "klinikum", "gesellschaft", "verein", "stiftung", "werk",
    "werke", "partner", "express",
}  # fmt: skip
# Local parts of role mailboxes ("personal@firma.de"): ordinary words, not a name. As a variant
# they turned "Teamleiterin Personal" into an e-mail token. The full address stays a variant.
ROLE_MAILBOXES = {
    "personal", "info", "kontakt", "service", "office", "post", "mail", "email", "bewerbung",
    "karriere", "jobs", "verwaltung", "buero", "zentrale", "empfang", "support", "presse",
    "team", "noreply", "no-reply", "lohn", "gehalt", "buchhaltung", "personalabteilung",
    "betriebsrat", "datenschutz", "recht", "legal", "kanzlei", "sekretariat",
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Variant:
    form: str
    compact: bool  # matched against compacted text


def variants(entity_type: EntityType, value: str) -> set[Variant]:
    """Normalised surface forms under which ``value`` may appear in free text."""
    full = normalise(value)
    out: set[Variant] = set()
    if not full:
        return out
    out.add(Variant(full, False))

    if entity_type in IDENTIFIER_TYPES:
        c = compact(value)
        if len(c) >= 5:
            out.add(Variant(c, True))
        if entity_type is EntityType.PHONE:
            digits = re.sub(r"\D", "", value)
            if digits.startswith("00"):
                digits = digits[2:]
            if digits.startswith("49"):
                out.add(Variant("0" + digits[2:], True))
                out.add(Variant(digits, True))
            elif digits.startswith("0"):
                out.add(Variant("49" + digits[1:], True))
                out.add(Variant(digits, True))
        if entity_type is EntityType.EMAIL and "@" in full:
            local = full.split("@", 1)[0]
            if len(local) >= 5 and local not in ROLE_MAILBOXES and local not in COMMON_WORDS:
                out.add(Variant(local, False))
        return out

    if entity_type is EntityType.PERSON:
        parts = [p for p in re.split(r"[\s]+", full) if p]
        for part in parts:
            if part.strip(".") in _PERSON_STOP or part in COMMON_WORDS:
                continue
            if len(part) >= 3:
                out.add(Variant(part, False))
            for sub in part.split("-"):
                if len(sub) >= 3 and sub not in _PERSON_STOP and sub not in COMMON_WORDS:
                    out.add(Variant(sub, False))
    elif entity_type is EntityType.ORGANISATION:
        base = _LEGAL_FORMS.sub("", full).strip()
        if base and base != full:
            out.add(Variant(base, False))
        words = base.split()
        if words and len(words[0]) >= 4 and words[0] not in GENERIC_ORG_WORDS:
            out.add(Variant(words[0], False))
        c = compact(base)
        if len(c) >= 6:
            out.add(Variant(c, True))  # "quellwindlogistik" in e-mail addresses / domains
    elif entity_type is EntityType.ADDRESS:
        street_part = normalise(value.split(",")[0]) if "," in value else full
        out.add(Variant(street_part, False))
        street = re.sub(r"\s*\d+\s*[a-z]?$", "", street_part).strip()
        if len(street) >= 5:
            out.add(Variant(street, False))
        for plz in re.findall(r"\b\d{5}\b", value):
            out.add(Variant(plz, True))
    return out


# ---- tokenisation for dictionary matching -------------------------------------------------

_WORD = re.compile(r"\+?[0-9A-Za-zÀ-ÖØ-öø-ÿĀ-žß_@]+(?:[.\-/'’&][0-9A-Za-zÀ-ÖØ-öø-ÿĀ-žß_@]+)*")
MAX_NGRAM = 8


@dataclass(frozen=True, slots=True)
class Candidate:
    start: int
    end: int
    forms: tuple[Variant, ...]


def candidates(text: str, max_ngram: int = MAX_NGRAM) -> Iterator[Candidate]:
    """All word n-grams of ``text`` with their normalised forms (spaced, compact, genitive)."""
    words = [(m.start(), m.end()) for m in _WORD.finditer(text)]
    for i in range(len(words)):
        for j in range(i, min(i + max_ngram, len(words))):
            start, end = words[i][0], words[j][1]
            surface = text[start:end]
            spaced = normalise(surface)
            if not spaced:
                continue
            forms = {Variant(spaced, False)}
            gen = strip_genitive(spaced)
            if gen:
                forms.add(Variant(gen, False))
            c = compact(surface)
            if len(c) >= 5:
                forms.add(Variant(c, True))
            yield Candidate(start, end, tuple(forms))


# ---- pipeline outcome contracts -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DictMatch:
    """A span of text that matches a value already in the case's vault."""

    start: int
    end: int
    token: str


@dataclass(frozen=True, slots=True)
class Finding:
    """A residual detection. Never carries the text itself."""

    entity_type: str
    start: int
    end: int
    detector: str


@dataclass(frozen=True, slots=True)
class FailClosed:
    reason: str  # "detector_unavailable" | "residual_pii" | "pipeline_error"
    detector: str | None = None
    findings: tuple[Finding, ...] = ()


@dataclass(frozen=True, slots=True)
class Accepted:
    text: str
    scope: str
    receipt: str
    tokens: tuple[str, ...] = field(default=())
    generalisations: tuple[str, ...] = field(default=())
    # Replaced/generalised ranges in input offsets (for redacting document images).
    redactions: tuple[tuple[int, int], ...] = field(default=())
