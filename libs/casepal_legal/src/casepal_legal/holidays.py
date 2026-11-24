"""Statutory public holidays in Germany per Bundesland (for § 193 BGB).

Holidays valid only in parts of a state (Fronleichnam in parts of Saxony and Thuringia,
Mariä Himmelfahrt in Catholic municipalities of Bavaria, Augsburger Friedensfest) are not
included: ignoring them can only make a computed deadline *earlier*, never later.
"""

from __future__ import annotations

from datetime import date, timedelta
from enum import StrEnum


class Bundesland(StrEnum):
    BW = "BW"
    BY = "BY"
    BE = "BE"
    BB = "BB"
    HB = "HB"
    HH = "HH"
    HE = "HE"
    MV = "MV"
    NI = "NI"
    NW = "NW"
    RP = "RP"
    SL = "SL"
    SN = "SN"
    ST = "ST"
    SH = "SH"
    TH = "TH"


NAMES: dict[Bundesland, str] = {
    Bundesland.BW: "Baden-Württemberg",
    Bundesland.BY: "Bayern",
    Bundesland.BE: "Berlin",
    Bundesland.BB: "Brandenburg",
    Bundesland.HB: "Bremen",
    Bundesland.HH: "Hamburg",
    Bundesland.HE: "Hessen",
    Bundesland.MV: "Mecklenburg-Vorpommern",
    Bundesland.NI: "Niedersachsen",
    Bundesland.NW: "Nordrhein-Westfalen",
    Bundesland.RP: "Rheinland-Pfalz",
    Bundesland.SL: "Saarland",
    Bundesland.SN: "Sachsen",
    Bundesland.ST: "Sachsen-Anhalt",
    Bundesland.SH: "Schleswig-Holstein",
    Bundesland.TH: "Thüringen",
}


def easter_sunday(year: int) -> date:
    """Gregorian Easter (anonymous Gregorian algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(year, month, day + 1)


def holidays(year: int, state: Bundesland | None) -> dict[date, str]:
    """Holidays for ``year``; ``state=None`` → only nationwide holidays."""
    easter = easter_sunday(year)
    out: dict[date, str] = {
        date(year, 1, 1): "Neujahr",
        easter - timedelta(days=2): "Karfreitag",
        easter + timedelta(days=1): "Ostermontag",
        date(year, 5, 1): "Tag der Arbeit",
        easter + timedelta(days=39): "Christi Himmelfahrt",
        easter + timedelta(days=50): "Pfingstmontag",
        date(year, 10, 3): "Tag der Deutschen Einheit",
        date(year, 12, 25): "1. Weihnachtstag",
        date(year, 12, 26): "2. Weihnachtstag",
    }
    if year == 2017:
        out[date(2017, 10, 31)] = "Reformationstag (bundesweit 2017)"
    if state is None:
        return out
    s = state

    def add(day: date, name: str, states: set[Bundesland], since: int | None = None) -> None:
        if s in states and (since is None or year >= since):
            out[day] = name

    B = Bundesland
    add(date(year, 1, 6), "Heilige Drei Könige", {B.BW, B.BY, B.ST})
    add(date(year, 3, 8), "Internationaler Frauentag", {B.BE}, since=2019)
    if s is B.MV and year >= 2023:
        out[date(year, 3, 8)] = "Internationaler Frauentag"
    add(easter, "Ostersonntag", {B.BB})
    add(easter + timedelta(days=49), "Pfingstsonntag", {B.BB})
    add(easter + timedelta(days=60), "Fronleichnam", {B.BW, B.BY, B.HE, B.NW, B.RP, B.SL})
    add(date(year, 8, 15), "Mariä Himmelfahrt", {B.SL})
    add(date(year, 9, 20), "Weltkindertag", {B.TH}, since=2019)
    add(date(year, 10, 31), "Reformationstag", {B.BB, B.MV, B.SN, B.ST, B.TH})
    add(date(year, 10, 31), "Reformationstag", {B.HB, B.HH, B.NI, B.SH}, since=2018)
    add(date(year, 11, 1), "Allerheiligen", {B.BW, B.BY, B.NW, B.RP, B.SL})
    if s is B.SN:  # Buß- und Bettag: the Wednesday before 23 November
        nov23 = date(year, 11, 23)
        out[nov23 - timedelta(days=(nov23.weekday() - 2) % 7 or 7)] = "Buß- und Bettag"
    if s is B.BE and year in (2020, 2025):
        out[date(year, 5, 8)] = "Tag der Befreiung"
    return out


def detect_bundesland(texts: list[str]) -> Bundesland | None:
    """The Bundesland if exactly one is named in the texts (generalised locations, ADR-0006)."""
    found: set[Bundesland] = set()
    for text in texts:
        for state, name in NAMES.items():
            if name in text:
                found.add(state)
    # "Sachsen" is contained in "Sachsen-Anhalt"
    if Bundesland.ST in found and not any(
        "Sachsen" in t.replace("Sachsen-Anhalt", "") for t in texts
    ):
        found.discard(Bundesland.SN)
    return found.pop() if len(found) == 1 else None
