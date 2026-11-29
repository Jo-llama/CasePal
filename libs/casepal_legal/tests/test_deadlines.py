from __future__ import annotations

from datetime import date

import pytest

from casepal_legal.deadlines import ReceiptInfo, klagefrist, parse_dates
from casepal_legal.holidays import Bundesland, detect_bundesland, easter_sunday, holidays


@pytest.mark.parametrize(
    ("year", "easter"),
    [(2024, date(2024, 3, 31)), (2025, date(2025, 4, 20)), (2026, date(2026, 4, 5))],
)
def test_easter(year: int, easter: date) -> None:
    assert easter_sunday(year) == easter


def test_state_holidays() -> None:
    hh, by, sn = (holidays(2025, s) for s in (Bundesland.HH, Bundesland.BY, Bundesland.SN))
    assert date(2025, 10, 31) in hh
    assert date(2025, 10, 31) not in by
    assert date(2025, 11, 1) in by
    assert date(2025, 11, 1) not in hh
    assert date(2026, 6, 4) in holidays(2026, Bundesland.BY)  # Fronleichnam
    assert date(2025, 11, 19) in sn  # Buß- und Bettag
    assert date(2026, 11, 18) in holidays(2026, Bundesland.SN)
    assert date(2017, 10, 31) in holidays(2017, Bundesland.BY)  # nationwide in 2017
    assert date(2025, 10, 31) not in holidays(2025, None)
    assert date(2025, 3, 8) in holidays(2025, Bundesland.BE)


def test_bundesland_detection() -> None:
    assert detect_bundesland(["Arbeitsort: Hamburg"]) is Bundesland.HH
    assert detect_bundesland(["Betrieb in Sachsen-Anhalt"]) is Bundesland.ST
    assert detect_bundesland(["Sachsen", "Sachsen-Anhalt"]) is None  # ambiguous
    assert detect_bundesland(["keine Angabe"]) is None


def test_date_parsing() -> None:
    assert parse_dates("am 3. November 2026 im Briefkasten, Brief vom 31.10.26") == [
        date(2026, 11, 3),
        date(2026, 10, 31),
    ]
    assert parse_dates("31.02.2026 und 1.3.2026") == [date(2026, 3, 1)]


TODAY = date(2026, 11, 10)


def _deadline(text: str, state: Bundesland | None, today: date = TODAY, certain: bool = True):
    found = klagefrist(ReceiptInfo(text, certain), state, today)
    assert found is not None
    return found


def test_three_weeks_same_weekday() -> None:
    d = _deadline("03.11.2026, persönlich übergeben", Bundesland.HH)  # Tuesday
    assert d.end == date(2026, 11, 24)  # Tuesday three weeks later (§ 188 Abs. 2 BGB)
    assert d.remaining_days == 14
    assert not d.urgent
    assert not d.expired
    assert d.basis.startswith("§ 4 S. 1 KSchG")
    assert any("§ 187 Abs. 1 BGB" in s for s in d.steps)
    assert "zu bestätigen" in d.note


def test_weekend_and_holiday_shift_depends_on_state() -> None:
    # Zugang Fri 10.10.2025 → Fri 31.10.2025: Reformationstag in Hamburg, not in Bavaria
    hh = _deadline("10.10.2025", Bundesland.HH, date(2025, 10, 20))
    by = _deadline("10.10.2025", Bundesland.BY, date(2025, 10, 20))
    assert hh.end == date(2025, 11, 3)  # → Saturday, Sunday → Monday
    assert by.end == date(2025, 10, 31)
    assert any("Reformationstag" in s for s in hh.steps)


def test_christmas_shift() -> None:
    d = _deadline("05.12.2025", Bundesland.NW, date(2025, 12, 10))
    assert d.end == date(2025, 12, 29)  # Fri 26.12. holiday → Sat → Sun → Mon


def test_unknown_state_is_conservative_and_warned() -> None:
    hh = _deadline("10.10.2025", Bundesland.HH, date(2025, 10, 20))
    unknown = _deadline("10.10.2025", None, date(2025, 10, 20))
    assert unknown.end <= hh.end  # never later
    assert any("Bundesland" in w for w in unknown.warnings)


def test_urgent_expired_and_warnings() -> None:
    urgent = _deadline("03.11.2026", Bundesland.HH, date(2026, 11, 19), certain=False)
    assert urgent.urgent
    assert urgent.remaining_days == 5
    assert any("nicht sicher" in w for w in urgent.warnings)
    expired = _deadline("03.11.2026", Bundesland.HH, date(2026, 11, 30))
    assert expired.expired
    assert not expired.urgent
    mailbox = _deadline("3. November 2026, lag im Briefkasten", Bundesland.HH)
    assert any("Einwurf" in w for w in mailbox.warnings)


def test_no_date_no_deadline() -> None:
    assert klagefrist(ReceiptInfo("weiß ich nicht mehr"), Bundesland.HH, TODAY) is None
