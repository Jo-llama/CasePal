"""Dates of the synthetic demo case, relative to the day the demo runs.

The Kündigung was received 18 days ago, so the three-week Klagefrist (§ 4 KSchG) ends in three
days, or in up to seven when a weekend or holidays move it (§ 193 BGB): open, and within the seven
days in which CasePal flags it as urgent. The other dates keep their distance to it, so the
planted issues hold on any demo day (``tests/test_demo.py``):

* the letter is dated the last workday before the Zugang, and the Betriebsrat was told on a
  workday three to five days before it: its week (§ 102 Abs. 2 BetrVG) was not over when the
  letter was written;
* the letter names the end of the next month; seven years of service need two months to the end
  of a month (§ 622 Abs. 2 Nr. 2 BGB);
* the severance offer expires before the Klagefrist.

All names and numbers are invented.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

MONTHLY_SALARY = 3_450
SHIFT_ALLOWANCE = 180

_WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
_MONTHS = (
    "Januar", "Februar", "März", "April", "Mai", "Juni",
    "Juli", "August", "September", "Oktober", "November", "Dezember",
)  # fmt: skip


def de(day: date) -> str:
    return day.strftime("%d.%m.%Y")


def weekday(day: date) -> str:
    return _WEEKDAYS[day.weekday()]


def month_name(month: int) -> str:
    return _MONTHS[month - 1]


def _add_months(day: date, months: int) -> date:
    """Same day of month, clamped to the month's length."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day.day, _month_end(year, month + 1).day))


def _month_end(year: int, month: int) -> date:
    first_next = date(year + month // 12, month % 12 + 1, 1)
    return first_next - timedelta(days=1)


def _weekday_before(day: date) -> date:
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


@dataclass(frozen=True)
class Timeline:
    today: date
    zugang: date  # the letter was in the letterbox
    letter: date  # date on the letter
    br_informed: date  # Betriebsrat told (Anhörung)
    notice_stated: date  # "zum …" in the letter (too early)
    notice_correct: date  # two months to the end of a month
    merge: date  # shifts merged from
    offer_sent: date  # e-mail with the Aufhebungsvertrag
    offer_deadline: date  # sign by
    release_from: date  # Freistellung in the offer
    abmahnung: date
    incidents: tuple[date, date]  # late shift handovers named in the Abmahnung
    start: date  # employment
    contract_signed: date
    promotion: date  # shift lead
    promotion_signed: date
    payslips: tuple[tuple[int, int], ...]  # (year, month), the three months before the Zugang
    colleague_since: int  # year Herr Becker joined

    @property
    def years_of_service(self) -> int:
        years = self.zugang.year - self.start.year
        if (self.zugang.month, self.zugang.day) < (self.start.month, self.start.day):
            years -= 1
        return years

    @property
    def monthly(self) -> int:
        return MONTHLY_SALARY + SHIFT_ALLOWANCE

    @property
    def severance(self) -> int:
        return round(0.5 * self.years_of_service * self.monthly)


def timeline(today: date) -> Timeline:
    zugang = today - timedelta(days=18)
    letter = _weekday_before(zugang - timedelta(days=1))
    next_month = _add_months(zugang.replace(day=1), 1)
    notice_stated = _month_end(next_month.year, next_month.month)
    two_months = _add_months(zugang, 2)
    notice_correct = _month_end(two_months.year, two_months.month)
    offer_sent = zugang + timedelta(days=15)
    abmahnung = _weekday_before(zugang - timedelta(days=250))
    start = _add_months(zugang.replace(day=1), -(7 * 12 + 8))
    promotion = _add_months(start, 40)
    months = [_add_months(zugang.replace(day=1), -n) for n in (3, 2, 1)]
    return Timeline(
        today=today,
        zugang=zugang,
        letter=letter,
        br_informed=_weekday_before(letter - timedelta(days=3)),
        notice_stated=notice_stated,
        notice_correct=notice_correct,
        merge=notice_stated + timedelta(days=1),
        offer_sent=offer_sent,
        offer_deadline=offer_sent + timedelta(days=5),
        release_from=offer_sent + timedelta(days=7),
        abmahnung=abmahnung,
        incidents=(abmahnung - timedelta(days=17), abmahnung - timedelta(days=10)),
        start=start,
        contract_signed=start - timedelta(days=14),
        promotion=promotion,
        promotion_signed=promotion - timedelta(days=11),
        payslips=tuple((m.year, m.month) for m in months),
        colleague_since=zugang.year - 3,
    )
