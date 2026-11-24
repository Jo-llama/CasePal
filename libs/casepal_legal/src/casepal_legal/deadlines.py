"""Deadlines calculated in code, never by the model (ADR-0012).

Every result is labelled "to be confirmed by the lawyer". The client never sees deadlines.

Klagefrist § 4 S. 1 KSchG: three weeks after receipt (Zugang) of the written dismissal.
* § 187 Abs. 1 BGB: the day of receipt is not counted.
* § 188 Abs. 2 BGB: the period ends at the end of the day of the third week that has the same
  weekday as the day of receipt.
* § 193 BGB: if that day is a Saturday, Sunday or a public holiday at the place where the
  declaration is to be made (the labour court), the period ends on the next working day.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from casepal_legal.holidays import NAMES, Bundesland, holidays

URGENT_DAYS = 7
CONFIRM_NOTE = "Von der Anwältin/vom Anwalt zu bestätigen."

_MONTHS = {
    "januar": 1, "jänner": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5,
    "juni": 6, "juli": 7, "august": 8, "september": 9, "oktober": 10, "november": 11,
    "dezember": 12,
}  # fmt: skip
_NUMERIC = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4}|\d{2})\b")
_WRITTEN = re.compile(r"\b(\d{1,2})\.\s*([A-Za-zÄÖÜäöü]+)\s+(\d{4})\b")
_WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")


def parse_dates(text: str) -> list[date]:
    """German dates in order of appearance: 03.11.2026, 3.11.26, 3. November 2026."""
    found: list[tuple[int, date]] = []
    for m in _NUMERIC.finditer(text):
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        year += 2000 if year < 100 else 0
        try:
            found.append((m.start(), date(year, month, day)))
        except ValueError:
            continue
    for m in _WRITTEN.finditer(text):
        month_no = _MONTHS.get(m.group(2).casefold())
        if month_no is None:
            continue
        try:
            found.append((m.start(), date(int(m.group(3)), month_no, int(m.group(1)))))
        except ValueError:
            continue
    return [d for _, d in sorted(found)]


def german(d: date) -> str:
    return f"{_WEEKDAYS[d.weekday()]}, {d.strftime('%d.%m.%Y')}"


@dataclass(frozen=True, slots=True)
class Deadline:
    key: str
    title: str
    basis: str
    start: date
    end: date
    steps: tuple[str, ...]
    remaining_days: int
    urgent: bool
    expired: bool
    warnings: tuple[str, ...] = ()
    note: str = CONFIRM_NOTE

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "title": self.title,
            "basis": self.basis,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "end_text": german(self.end),
            "steps": list(self.steps),
            "remaining_days": self.remaining_days,
            "urgent": self.urgent,
            "expired": self.expired,
            "warnings": list(self.warnings),
            "note": self.note,
        }


@dataclass(frozen=True, slots=True)
class ReceiptInfo:
    """What the intake knows about the receipt of the dismissal."""

    text: str  # the zugang_datum fact (pseudonymised; dates are kept)
    certain: bool = True
    extra_warnings: tuple[str, ...] = field(default=())


def shift_to_working_day(day: date, state: Bundesland | None) -> tuple[date, list[str]]:
    steps: list[str] = []
    while True:
        names = holidays(day.year, state)
        if day.weekday() == 5:
            reason = "Samstag"
        elif day.weekday() == 6:
            reason = "Sonntag"
        elif day in names:
            reason = f"Feiertag ({names[day]})"
        else:
            return day, steps
        nxt = day + timedelta(days=1)
        steps.append(f"§ 193 BGB: {german(day)} ist {reason} → Fristende verschiebt sich")
        day = nxt


def klagefrist(receipt: ReceiptInfo, state: Bundesland | None, today: date) -> Deadline | None:
    dates = parse_dates(receipt.text)
    if not dates:
        return None
    start = dates[0]
    warnings: list[str] = list(receipt.extra_warnings)
    if len(set(dates)) > 1:
        warnings.append("Mehrere Daten in der Angabe zum Zugang – das erste wurde verwendet.")
    if not receipt.certain:
        warnings.append("Zugangsdatum ist nicht sicher angegeben.")
    lowered = receipt.text.casefold()
    if "briefkasten" in lowered or "einwurf" in lowered:
        warnings.append(
            "Zugang durch Einwurf: Zugang ggf. erst zu dem Zeitpunkt, zu dem mit der Leerung zu "
            "rechnen ist (z. B. Einwurf am späten Abend → Folgetag)."
        )
    if state is None:
        warnings.append(
            "Bundesland des Arbeitsgerichts unbekannt: nur bundesweite Feiertage berücksichtigt "
            "(das Fristende kann dadurch nur früher, nie später liegen)."
        )
    steps = [
        f"Zugang: {german(start)}",
        "§ 187 Abs. 1 BGB: der Tag des Zugangs wird nicht mitgerechnet",
    ]
    raw_end = start + timedelta(weeks=3)
    steps.append(
        f"§ 188 Abs. 2 BGB: drei Wochen enden mit Ablauf des {german(raw_end)} "
        f"(gleicher Wochentag wie der Zugang)"
    )
    end, shifts = shift_to_working_day(raw_end, state)
    steps += shifts
    if state is not None:
        steps.append(f"Feiertage: bundesweit und {NAMES[state]}")
    remaining = (end - today).days
    return Deadline(
        key="klagefrist_4_kschg",
        title="Klagefrist (Kündigungsschutzklage)",
        basis="§ 4 S. 1 KSchG i. V. m. §§ 187 Abs. 1, 188 Abs. 2, 193 BGB",
        start=start,
        end=end,
        steps=tuple(steps),
        remaining_days=remaining,
        urgent=0 <= remaining <= URGENT_DAYS,
        expired=remaining < 0,
        warnings=tuple(warnings),
    )
