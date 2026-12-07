"""Document types: a generic name for an uploaded document, from its pseudonymised text.

The name comes from the template's rules, never from the file name (which may carry a name)
and never from the model. Texts are synthetic and already pseudonymised, as the worker has them.
"""

from __future__ import annotations

import pytest

from casepal_api.templates import TemplateRegistry

LETTER = """[ARBEITGEBER_1]
[ADRESSE_1] - [ADRESSE_3] - Tel. [TELEFON_1]
[ORT_1], 18.11.2026
Kündigung Ihres Arbeitsverhältnisses - Personalnummer [PERSONALNUMMER_1]
Sehr geehrter Herr [PERSON_1],
hiermit kündigen wir das mit Ihnen bestehende Arbeitsverhältnis ordentlich zum 31.12.2026."""

WARNING = """[ORGANISATION_4]
[ORT_1], 13.03.2026
Abmahnung
Sehr geehrter Herr [PERSON_1],
wir müssen Sie wegen folgenden Fehlverhaltens abmahnen: verspätete Schichtübergabe.
Im Wiederholungsfall müssen Sie mit einer Kündigung rechnen."""

CONTRACT = """ARBEITSVERTRAG
zwischen der [ORGANISATION_4], vertreten durch den Geschäftsführer [PERSON_8]
§ 3 Kündigung: Es gelten die gesetzlichen Kündigungsfristen."""

PAYSLIP = """[ORGANISATION_1]
Entgeltabrechnung August 2026
Name [PERSON_1]
Personalnummer [PERSONALNUMMER_1]
Gesamtbrutto 3.630,00 €"""

OFFER_MAIL = """Ausdruck aus dem Webmail-Postfach · 04.12.2026 18:42
Von: [PERSON_8] ‹[EMAIL_3]›
An: [EMAIL_1]
Betreff: Ihr Ausscheiden – Angebot einer einvernehmlichen Lösung
Anhang: Aufhebungsvertrag_Entwurf.pdf (148 KB)
Hallo Herr [PERSON_1],"""

PLAIN_MAIL = """Von: [PERSON_8] ‹[EMAIL_3]›
An: [EMAIL_1]
Betreff: Schichtplan Dezember
Hallo [PERSON_1], anbei der Plan."""


@pytest.mark.parametrize(
    ("text", "key", "label", "checklist"),
    [
        (LETTER, "kuendigung", "Kündigungsschreiben", "kuendigungsschreiben"),
        # the warning of a dismissal at the end does not make a warning letter a dismissal
        (WARNING, "abmahnung", "Abmahnung", "abmahnungen"),
        # nor do the contract's notice clauses make it one
        (CONTRACT, "arbeitsvertrag", "Arbeitsvertrag", "arbeitsvertrag"),
        (PAYSLIP, "gehaltsabrechnung", "Gehaltsabrechnung", "gehaltsabrechnungen"),
        # an e-mail is named by what it is about; its header alone only says "E-Mail"
        (OFFER_MAIL, "aufhebungsangebot", "Angebot Aufhebungsvertrag", "schriftverkehr"),
        (PLAIN_MAIL, "email", "E-Mail", "schriftverkehr"),
    ],
)
def test_a_document_is_named_by_its_content(
    text: str, key: str, label: str, checklist: str
) -> None:
    template = TemplateRegistry().get("kuendigung")
    assert template is not None
    found = template.classify(text)
    assert found is not None
    assert (found.key, found.label, found.checklist) == (key, label, checklist)


def test_an_unknown_document_has_no_type() -> None:
    template = TemplateRegistry().get("kuendigung")
    assert template is not None
    assert template.classify("Rezept: Mehl, Zucker, Eier.") is None
    assert template.classify("") is None


def test_every_type_names_a_checklist_item_of_its_template() -> None:
    for template in TemplateRegistry().all():
        for doc_type in template.document_types:
            assert doc_type.checklist is None or template.document(doc_type.checklist)
            assert template.document_type(doc_type.key) is doc_type
