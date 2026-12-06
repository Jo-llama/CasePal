"""Whether a statute's indexed version needs checking against the case's Stichtag (ADR-0021).

The index holds only the current version of each law (ADR-0020). GII's Stand is the date of the
latest amending law, not the date it took effect, and it applies to the whole law, not to a
single §. So code can only say when the cited text *may* differ from the one in force on the
Stichtag; the lawyer checks the version. Deterministic, like deadlines and citation checks
(ADR-0011, ADR-0012): never model output.
"""

from __future__ import annotations

import calendar
from datetime import date
from enum import StrEnum

# Amendments often take effect months after enactment (1 January of the next year is common);
# an amending law this close before the Stichtag may not have been in force on it.
NEAR_MONTHS = 24


class Fassung(StrEnum):
    NACH_STICHTAG = "nach_stichtag"  # amended after the Stichtag: the text may differ
    KURZ_VOR_STICHTAG = "kurz_vor_stichtag"  # amended shortly before: check when it took effect
    STAND_UNBEKANNT = "stand_unbekannt"  # no parseable Stand: the version is unknown


def _months_before(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 - months
    year, month = divmod(month_index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def classify(stand: date | None, stichtag: date) -> Fassung | None:
    """None when the indexed version was certainly in force on the Stichtag already."""
    if stand is None:
        return Fassung.STAND_UNBEKANNT
    if stand > stichtag:
        return Fassung.NACH_STICHTAG
    if stand >= _months_before(stichtag, NEAR_MONTHS):
        return Fassung.KURZ_VOR_STICHTAG
    return None
