"""Which statute versions need checking against the case's reference date (Stichtag).

GII's Stand is the date of the latest amending law, not the date it took effect, so an amendment
made shortly before the Stichtag may only have taken effect after it.
"""

from __future__ import annotations

from datetime import date

import pytest

from casepal_legal.fassung import NEAR_MONTHS, Fassung, classify

STICHTAG = date(2026, 11, 3)


@pytest.mark.parametrize(
    ("stand", "expected"),
    [
        (date(2026, 11, 4), Fassung.NACH_STICHTAG),  # amended after: the text may differ
        (date(2026, 11, 3), Fassung.KURZ_VOR_STICHTAG),  # enacted that day, in force later?
        (date(2026, 7, 23), Fassung.KURZ_VOR_STICHTAG),
        (date(2024, 11, 3), Fassung.KURZ_VOR_STICHTAG),  # exactly 24 months before
        (date(2024, 11, 2), None),
        (date(2021, 6, 14), None),
        (None, Fassung.STAND_UNBEKANNT),  # no parseable Stand: never passes silently
    ],
)
def test_classify(stand: date | None, expected: Fassung | None) -> None:
    assert classify(stand, STICHTAG) is expected


def test_the_window_is_24_months() -> None:
    assert NEAR_MONTHS == 24


def test_a_leap_day_stichtag() -> None:
    leap = date(2028, 2, 29)
    assert classify(date(2026, 2, 28), leap) is Fassung.KURZ_VOR_STICHTAG  # 2026 has no 29.2.
    assert classify(date(2026, 2, 27), leap) is None
