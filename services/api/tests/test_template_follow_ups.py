"""Follow-up points: a point the template asks only once the client's answer calls for it.

The condition is config (``ask_if``, the trigger schema of the points of law) and is checked by
code on the client's recorded answers, never by the model (ADR-0027).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from casepal_api.agent.agent import IntakeAgent
from casepal_api.db import Fact
from casepal_api.templates import TemplateRegistry

_TEMPLATE = TemplateRegistry().get("kuendigung")
assert _TEMPLATE is not None
T = _TEMPLATE
ALWAYS = list(T.required_keys)


def _open(answers: dict[str, str]) -> list[str]:
    return T.open_points(set(answers), {k: [v] for k, v in answers.items()})


def test_follow_ups_are_not_always_required() -> None:
    assert "betriebsrat" in ALWAYS
    assert "betriebsrat_anhoerung" not in ALWAYS
    assert "abfindung_frist" not in ALWAYS
    assert _open({}) == ALWAYS


def test_the_hearing_is_asked_once_there_is_a_works_council() -> None:
    answers = dict.fromkeys(ALWAYS, "Ja")
    answers["betriebsrat"] = "Ja, Frau [PERSON_2] ist im Betriebsrat."
    assert _open(answers) == ["betriebsrat_anhoerung"]
    answers["betriebsrat_anhoerung"] = "Erst am 16.11.2026 informiert."
    assert _open(answers) == []


@pytest.mark.parametrize(
    "answer", ["Nein.", "Bei uns gibt es keinen Betriebsrat.", "Weiß ich nicht."]
)
def test_no_hearing_question_without_a_works_council(answer: str) -> None:
    answers = dict.fromkeys(ALWAYS, "Ja")
    answers["betriebsrat"] = answer
    assert _open(answers) == []


def test_an_answer_the_client_does_not_know_triggers_nothing() -> None:
    # "unbekannt" answers count as answered but are not passed as values
    answered = set(ALWAYS)
    values = {k: ["Ja"] for k in ALWAYS if k != "betriebsrat"}
    assert T.open_points(answered, values) == []


def test_the_deadline_of_an_offer_is_asked() -> None:
    answers = dict.fromkeys(ALWAYS, "Ja")
    answers["betriebsrat"] = "Nein."
    answers["abfindungsangebot"] = "Ja, ein Aufhebungsvertrag per E-Mail."
    assert _open(answers) == ["abfindung_frist"]
    answers["abfindungsangebot"] = "Nein, kein Angebot."
    assert _open(answers) == []


def _fact(key: str, value: str, source: str = "message", certainty: str = "sicher") -> Fact:
    return Fact(key=key, value=value, source_kind=source, certainty=certainty)


def test_a_document_calls_for_a_follow_up_the_client_has_not_spoken_to() -> None:
    # Documents first: the offer and its deadline are only in an e-mail. The deadline is put to
    # the client to confirm (it can end before the deadline for the claim).
    facts = [_fact(k, "Ja") for k in ALWAYS if k != "betriebsrat"]
    facts.append(_fact("betriebsrat", "Nein."))
    facts.append(_fact("abfindungsangebot", "Aufhebungsvertrag angeboten", source="document"))
    assert IntakeAgent.open_points(facts, T) == ["abfindung_frist"]


def test_the_clients_answer_outweighs_the_document() -> None:
    facts = [_fact(k, "Ja") for k in ALWAYS if k != "betriebsrat"]
    facts.append(_fact("betriebsrat", "Der Betriebsrat wurde angehört.", source="document"))
    # not yet answered: the letter calls for the follow-up, asked after the point itself
    assert IntakeAgent.open_points(facts, T) == ["betriebsrat", "betriebsrat_anhoerung"]
    facts.append(_fact("betriebsrat", "Weiß ich nicht.", certainty="unbekannt"))
    assert IntakeAgent.open_points(facts, T) == []
    facts[-1] = _fact("betriebsrat", "Nein, bei uns gibt es keinen.")
    assert IntakeAgent.open_points(facts, T) == []
    facts[-1] = _fact("betriebsrat", "Ja.")
    assert IntakeAgent.open_points(facts, T) == ["betriebsrat_anhoerung"]


def _registry(tmp_path: Path, facts: str) -> TemplateRegistry:
    (tmp_path / "t.yaml").write_text(
        f"id: t\nversion: 1\narea_of_law: x\ntitle: {{de: T}}\nfacts:\n{facts}",
        encoding="utf-8",
    )
    return TemplateRegistry(tmp_path)


def test_a_follow_up_must_name_an_earlier_point(tmp_path: Path) -> None:
    child = "  - {key: b, required: true, label: B, ask_if: {fact: a, pattern: 'ja'}}\n"
    parent = "  - {key: a, required: true, label: A}\n"
    assert _registry(tmp_path, parent + child).get("t") is not None
    with pytest.raises(ValueError, match="ask_if"):
        _registry(tmp_path, child + parent)
    with pytest.raises(ValueError, match="ask_if"):
        _registry(tmp_path, child.replace("fact: a", "fact: z"))
