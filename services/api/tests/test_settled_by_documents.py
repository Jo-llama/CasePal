"""Points an uploaded document settles: no need to ask the client again.

The letter itself shows its form, signer, kind and stated grounds; a payslip shows the salary.
What the employer merely asserts (the works council was heard) or what only the client knows
(receipt, head count, special protection) is still asked. Which document type settles which
point is config (``settled_by``); the type is found by code, never by the model (ADR-0027).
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
LETTER, CONTRACT, PAYSLIP, WARNING, OFFER = "d-letter", "d-contract", "d-pay", "d-warn", "d-offer"
TYPES = {
    LETTER: "kuendigung",
    CONTRACT: "arbeitsvertrag",
    PAYSLIP: "gehaltsabrechnung",
    WARNING: "abmahnung",
    OFFER: "aufhebungsangebot",
}


def _doc(key: str, document: str, value: str = "laut Unterlage") -> Fact:
    return Fact(
        key=key,
        value=value,
        source_kind="document",
        source_document_id=document,
        certainty="sicher",
    )


def _client(key: str, value: str = "Ja") -> Fact:
    return Fact(key=key, value=value, source_kind="message", certainty="sicher")


# documents first: what the five demo documents say
DOCUMENTS_FIRST = [
    _doc("kuendigung_form", LETTER),
    _doc("unterzeichner", LETTER),
    _doc("kuendigungsart", LETTER),
    _doc("gruende", LETTER),
    _doc("betriebsrat", LETTER, "Der Betriebsrat wurde angehört."),
    _doc("betriebsrat_anhoerung", LETTER, "Der Betriebsrat wurde angehört."),
    _doc("vertragsart", CONTRACT),
    _doc("beschaeftigt_seit", CONTRACT),
    _doc("betriebsgroesse", CONTRACT, "Team von 14 Mitarbeitern"),
    _doc("bruttogehalt", PAYSLIP),
    _doc("abmahnungen", WARNING),
    _doc("abfindungsangebot", OFFER, "Aufhebungsvertrag angeboten"),
    _doc("abfindung_frist", OFFER, "bis 10.12.2026, 12 Uhr"),
]


def test_documents_settle_what_they_show_and_leave_what_the_client_knows() -> None:
    assert IntakeAgent.open_points(DOCUMENTS_FIRST, T, TYPES) == [
        "zugang_datum",  # the letter's date is not the day it arrived
        "betriebsgroesse",  # a team is not the business
        "betriebsrat",  # the employer's statement; the client may know otherwise
        "betriebsrat_anhoerung",
        "sonderkuendigungsschutz",  # only the client knows
        "abfindung_frist",  # has the client signed anything yet?
    ]


def test_only_the_settling_type_settles() -> None:
    # the salary in the contract may be old; only a payslip settles it
    facts = [_doc("bruttogehalt", CONTRACT)]
    assert "bruttogehalt" in IntakeAgent.open_points(facts, T, TYPES)
    # a document of unknown type settles nothing
    facts = [_doc("unterzeichner", "d-unknown")]
    assert "unterzeichner" in IntakeAgent.open_points(facts, T, TYPES | {"d-unknown": None})


def test_the_clients_answer_still_decides_follow_ups() -> None:
    facts = [*DOCUMENTS_FIRST, _client("betriebsrat", "Nein, bei uns gibt es keinen.")]
    assert "betriebsrat_anhoerung" not in IntakeAgent.open_points(facts, T, TYPES)


def test_settled_by_must_name_a_document_type(tmp_path: Path) -> None:
    (tmp_path / "t.yaml").write_text(
        "id: t\nversion: 1\narea_of_law: x\ntitle: {de: T}\n"
        "facts:\n  - {key: a, required: true, label: A, settled_by: [brief]}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="settled_by"):
        TemplateRegistry(tmp_path)
