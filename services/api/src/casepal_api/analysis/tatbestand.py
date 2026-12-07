"""Tatbestand built in code from the recorded facts (no model).

* chronological: facts are ordered by the first date in their value; undated facts follow in
  template order;
* undisputed and disputed/unclear facts are kept apart. In an intake only the client's side is
  known, so "unstreitig" means: stated as certain, not contradicted by a document or an earlier
  statement, and not the employer's position. Everything else is listed with the reason.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from casepal_api.db import Fact
from casepal_api.templates import CaseTemplate
from casepal_legal.deadlines import parse_dates

QUESTION_KEY = "rechtsfrage_mandant"
EMPLOYER_POSITION_KEYS = frozenset({"gruende"})  # the employer's stated reasons

_SOURCE = {
    "message": "Angabe im Gespräch",
    "document": "Unterlage",
    "client_correction": "Korrektur in der Zusammenfassung",
}


@dataclass
class Entry:
    fact_id: str
    key: str
    label: str
    value: str
    certainty: str
    source: str
    confirmed: bool
    dates: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "fact_id": self.fact_id,
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "certainty": self.certainty,
            "source": self.source,
            "confirmed": self.confirmed,
            "dates": self.dates,
            "reasons": self.reasons,
        }


_ACCUMULATING = frozenset({"sonstiges", QUESTION_KEY})


def _side(f: Fact) -> str:
    return "document" if f.source_kind == "document" else "client"


def _source(f: Fact) -> str:
    text = _SOURCE.get(f.source_kind, f.source_kind)
    if f.source_kind == "document" and f.source_page:
        text += f" (S. {f.source_page})"
    return text


def build(
    template: CaseTemplate,
    current: Sequence[Fact],
    superseded: Sequence[Fact],
    confirmed_ids: set[str],
) -> dict[str, list[dict[str, object]]]:
    order = {spec.key: i for i, spec in enumerate(template.facts)}
    labels = {spec.key: spec.report_label for spec in template.facts}
    labels.setdefault("sonstiges", "Sonstiges")
    undisputed: list[Entry] = []
    disputed: list[Entry] = []
    questions: list[Entry] = []
    for f in current:
        entry = Entry(
            fact_id=f.id,
            key=f.key,
            label=labels.get(f.key, f.key),
            value=f.value,
            certainty=f.certainty,
            source=_source(f),
            confirmed=f.id in confirmed_ids,
            dates=[d.isoformat() for d in parse_dates(f.value)],
        )
        if f.key == QUESTION_KEY:
            questions.append(entry)
            continue
        if f.certainty == "vermutet":
            entry.reasons.append("nur vermutet")
        elif f.certainty == "unbekannt":
            entry.reasons.append("unbekannt")
        if f.key in EMPLOYER_POSITION_KEYS:
            told = "laut Unterlage" if f.source_kind == "document" else "laut Mandant"
            entry.reasons.append(f"Darstellung des Arbeitgebers ({told}), streitig")
        # A document's statement and the client's account stand side by side (neither replaces
        # the other); where they differ, both are disputed and each names the other.
        other = next(
            (
                o
                for o in current
                if o.key == f.key
                and o.id != f.id
                and _side(o) != _side(f)
                and o.value != f.value
                and f.key not in _ACCUMULATING
            ),
            None,
        )
        if other is None:
            other = next(
                (
                    o
                    for o in superseded
                    if o.key == f.key and o.source_kind != f.source_kind and o.value != f.value
                ),
                None,
            )
        if other is not None:
            entry.reasons.append(f"abweichend: {_source(other)}: {other.value}")
        (disputed if entry.reasons else undisputed).append(entry)

    def chrono(e: Entry) -> tuple[int, str, int]:
        return (0 if e.dates else 1, e.dates[0] if e.dates else "", order.get(e.key, 999))

    return {
        "unstreitig": [e.as_dict() for e in sorted(undisputed, key=chrono)],
        "streitig": [e.as_dict() for e in sorted(disputed, key=chrono)],
        "fragen_mandant": [e.as_dict() for e in questions],
    }
