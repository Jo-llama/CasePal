"""Case deadlines and the urgent alert for the lawyer (ADR-0012).

The alert is raised as soon as the date of receipt is recorded (agent tool or client correction),
not only when a report is generated.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.db import Case, CaseAlert, Fact
from casepal_core.logging import get_logger
from casepal_legal.deadlines import Deadline, ReceiptInfo, klagefrist
from casepal_legal.holidays import Bundesland, detect_bundesland

_log = get_logger("deadlines")

RECEIPT_KEY = "zugang_datum"
WRITTEN_FORM_KEY = "kuendigung_form"
SPECIAL_PROTECTION_ISSUES = frozenset({"mutterschutz", "elternzeit", "schwerbehinderung"})


def case_bundesland(case: Case, facts: Sequence[Fact]) -> Bundesland | None:
    if case.bundesland:
        try:
            return Bundesland(case.bundesland)
        except ValueError:
            return None
    return detect_bundesland([f.value for f in facts])


def compute(
    case: Case, facts: Sequence[Fact], today: date, issue_keys: Sequence[str] = ()
) -> list[Deadline]:
    receipt = next((f for f in facts if f.key == RECEIPT_KEY), None)
    if receipt is None:
        return []
    warnings: list[str] = []
    form = next((f.value.casefold() for f in facts if f.key == WRITTEN_FORM_KEY), "")
    if any(word in form for word in ("mail", "whatsapp", "sms", "mündlich", "muendlich", "fax")):
        warnings.append(
            "Keine schriftliche Kündigung angegeben: die Klagefrist knüpft an den Zugang der "
            "schriftlichen Kündigung an – Frist vorsorglich wahren."
        )
    if SPECIAL_PROTECTION_ISSUES & set(issue_keys):
        warnings.append(
            "Bedarf die Kündigung der Zustimmung einer Behörde, läuft die Frist erst ab "
            "Bekanntgabe der Entscheidung an den Arbeitnehmer (§ 4 S. 4 KSchG)."
        )
    deadline = klagefrist(
        ReceiptInfo(
            text=receipt.value,
            certain=receipt.certainty == "sicher",
            extra_warnings=tuple(warnings),
        ),
        case_bundesland(case, facts),
        today,
    )
    return [deadline] if deadline else []


class DeadlineWatch:
    """Creates a CaseAlert when the Klagefrist is short or over."""

    def __init__(
        self, sessions: sessionmaker[Session], clock: Callable[[], datetime] | None = None
    ) -> None:
        self._sessions = sessions
        self._clock = clock or (lambda: datetime.now(UTC))

    def check(self, case_id: str) -> CaseAlert | None:
        with self._sessions.begin() as s:
            case = s.get(Case, case_id)
            if case is None:
                return None
            facts = list(
                s.scalars(select(Fact).where(Fact.case_id == case_id, Fact.superseded_by.is_(None)))
            )
            found = compute(case, facts, self._clock().date())
            if not found or not (found[0].urgent or found[0].expired):
                return None
            deadline = found[0]
            kind = "deadline_expired" if deadline.expired else "deadline_urgent"
            due = deadline.end.isoformat()
            existing = s.scalar(
                select(CaseAlert).where(
                    CaseAlert.case_id == case_id,
                    CaseAlert.kind == kind,
                    CaseAlert.due_date == due,
                )
            )
            if existing is not None:
                return existing
            source = next((f.id for f in facts if f.key == RECEIPT_KEY), None)
            alert = CaseAlert(case_id=case_id, kind=kind, due_date=due, source_fact_id=source)
            s.add(alert)
            s.flush()
        _log.warning("deadline.alert", case_id=case_id, status=kind, count=deadline.remaining_days)
        return alert
