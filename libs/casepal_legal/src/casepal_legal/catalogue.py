"""Issue catalogue: which Prüfungspunkte exist for a case type and when they apply (ADR-0021).

The catalogue is configuration (``config/legal/issues/<template>.yaml``). Issue selection is
deterministic: ``always`` issues, pattern triggers on recorded facts, and a tenure rule. The
search query of an issue is public text from the config file, sealed here as ``PublicLegalText``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from casepal_core.sealed import PublicLegalText, ReceiptKey
from casepal_legal.citations import extract
from casepal_legal.deadlines import parse_dates


@dataclass(frozen=True, slots=True)
class NormRef:
    raw: str  # "§ 1 Abs. 2 KSchG"
    law: str
    section: str
    paragraph: str | None = None


TENURE_FACTS = ("beschaeftigt_seit", "zugang_datum")


@dataclass(frozen=True, slots=True)
class Trigger:
    fact: str  # fact key or "*"
    pattern: re.Pattern[str]
    unless: re.Pattern[str] | None = None

    def matches(self, facts: Mapping[str, Sequence[str]]) -> bool:
        values = (
            [v for vs in facts.values() for v in vs]
            if self.fact == "*"
            else facts.get(self.fact, ())
        )
        for value in values:
            if self.unless is not None and self.unless.search(value):
                continue
            if self.pattern.search(value):
                return True
        return False


@dataclass(frozen=True, slots=True)
class Issue:
    key: str
    title: str
    question: str
    norms: tuple[NormRef, ...]
    query: str
    always: bool = False
    triggers: tuple[Trigger, ...] = ()
    tenure_below_months: int | None = None
    facts: tuple[str, ...] = ()  # facts the assessment rests on (config), besides the triggers

    @property
    def needed_facts(self) -> tuple[str, ...]:
        """Fact keys this issue rests on: configured, trigger and tenure facts, in order."""
        keys = list(self.facts)
        keys += [t.fact for t in self.triggers if t.fact != "*"]
        if self.tenure_below_months:
            keys += TENURE_FACTS
        return tuple(dict.fromkeys(keys))


@dataclass(frozen=True, slots=True)
class Selected:
    issue: Issue
    reason: str  # always | trigger:<fact> | tenure


def _norm_ref(raw: str) -> NormRef:
    found = [c for c in extract(raw) if c.kind == "norm"]
    if len(found) != 1 or not found[0].law or not found[0].section:
        raise ValueError(f"invalid norm reference in catalogue: {raw!r}")
    c = found[0]
    return NormRef(raw=raw, law=c.law, section=c.section, paragraph=c.paragraph)  # type: ignore[arg-type]


def _months_between(earlier: date, later: date) -> float:
    return (
        (later.year - earlier.year) * 12
        + (later.month - earlier.month)
        + (later.day - earlier.day) / 31
    )


@dataclass
class IssueCatalogue:
    template: str
    issues: tuple[Issue, ...]
    # The fact whose date decides which version of a law applies (e.g. Zugang der Kündigung).
    stichtag_fact: str | None = None
    stichtag_label: str = ""
    _receipts: ReceiptKey | None = field(default=None, repr=False)

    @classmethod
    def load(cls, path: Path, receipts: ReceiptKey | None = None) -> IssueCatalogue:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        issues: list[Issue] = []
        for item in raw["issues"]:
            triggers = tuple(
                Trigger(
                    fact=str(t["fact"]),
                    pattern=re.compile(str(t["pattern"]), re.IGNORECASE),
                    unless=re.compile(str(t["unless"]), re.IGNORECASE) if t.get("unless") else None,
                )
                for t in item.get("triggers") or ()
            )
            issues.append(
                Issue(
                    key=str(item["key"]),
                    title=str(item["title"]),
                    question=" ".join(str(item["question"]).split()),
                    norms=tuple(_norm_ref(n) for n in item["norms"]),
                    query=" ".join(str(item["query"]).split()),
                    always=bool(item.get("always", False)),
                    triggers=triggers,
                    tenure_below_months=item.get("tenure_below_months"),
                    facts=tuple(str(f) for f in item.get("facts") or ()),
                )
            )
        keys = [i.key for i in issues]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate issue keys")
        stichtag = raw.get("stichtag") or {}
        return cls(
            template=str(raw["template"]),
            issues=tuple(issues),
            stichtag_fact=str(stichtag["fact"]) if stichtag.get("fact") else None,
            stichtag_label=str(stichtag.get("label") or ""),
            _receipts=receipts,
        )

    def stichtag(self, facts: Mapping[str, Sequence[str]]) -> date | None:
        """The Stichtag from the recorded facts; None if not configured, recorded or readable."""
        if self.stichtag_fact is None:
            return None
        found = [d for v in facts.get(self.stichtag_fact, ()) for d in parse_dates(v)]
        return found[0] if found else None

    def get(self, key: str) -> Issue | None:
        return next((i for i in self.issues if i.key == key), None)

    def select(self, facts: Mapping[str, Sequence[str]]) -> list[Selected]:
        """Issues to examine for these facts (fact key → pseudonymised values)."""
        out: list[Selected] = []
        for issue in self.issues:
            if issue.always:
                out.append(Selected(issue, "always"))
                continue
            tenure = self._tenure_months(facts) if issue.tenure_below_months else None
            if tenure is not None and issue.tenure_below_months is not None:
                # the dates decide: a Probezeit clause in a years-old contract is no reason
                if tenure < issue.tenure_below_months:
                    out.append(Selected(issue, "tenure"))
                continue
            hit = next((t for t in issue.triggers if t.matches(facts)), None)
            if hit is not None:
                out.append(Selected(issue, f"trigger:{hit.fact}"))
        return out

    @staticmethod
    def _tenure_months(facts: Mapping[str, Sequence[str]]) -> float | None:
        """Months from the start of employment to receipt, if both dates are known."""
        start, end = TENURE_FACTS
        since = [d for v in facts.get(start, ()) for d in parse_dates(v)]
        received = [d for v in facts.get(end, ()) for d in parse_dates(v)]
        if not since or not received:
            return None
        return _months_between(since[0], received[0])

    def query_for(self, issue: Issue) -> PublicLegalText:
        """The issue's public search text (from config), sealed for the retriever."""
        if self._receipts is None:
            raise RuntimeError("catalogue loaded without receipts")
        return self._receipts.seal_public_legal(issue.query)
