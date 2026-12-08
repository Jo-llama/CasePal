"""Real detectors: Presidio + German spaCy model (slow) and the Azure replay."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from casepal_core.pii import EntityType
from casepal_pseudo.detectors.azure_language import AzureReplayDetector, _chunks
from casepal_pseudo.detectors.base import DetectorUnavailable
from casepal_pseudo.detectors.presidio_de import PresidioDetector

RECORDING = Path(__file__).resolve().parents[1] / "recordings" / "azure_pii_corpus.json"


def _found(detector: PresidioDetector, text: str) -> set[tuple[str, EntityType | None]]:
    return {(text[s.start : s.end], s.entity_type) for s in detector.detect(text)}


@pytest.mark.slow
@pytest.mark.parametrize(
    ("text", "value", "entity"),
    [
        ("Meine Steuer-ID ist 86 095 742 719.", "86 095 742 719", EntityType.STEUER_ID),
        ("SV-Nummer 65 170839 J 003", "65 170839 J 003", EntityType.SV_NUMMER),
        ("Personalnummer: P-47110815", "P-47110815", EntityType.PERSONALNUMMER),
        ("Kennzeichen HH-JB 4711", "HH-JB 4711", EntityType.KFZ_KENNZEICHEN),
        ("Aktenzeichen 3 Ca 4711/26", "3 Ca 4711/26", EntityType.OTHER_ID),
        ("Ich wohne im Fliederweg 17a.", "Fliederweg 17a", EntityType.ADDRESS),
        ("PLZ 21079 Hamburg", "21079 Hamburg", EntityType.ADDRESS),
        (
            "bei der Quellwind Logistik Nord GmbH",
            "Quellwind Logistik Nord GmbH",
            EntityType.ORGANISATION,
        ),
        (
            "Mail an rieke.vandersee@quellwind-logistik.example",
            "rieke.vandersee@quellwind-logistik.example",
            EntityType.EMAIL,
        ),
        ("Handy 0151 98765432", "0151 98765432", EntityType.PHONE),
        ("IBAN DE89 3704 0044 0532 0130 00", "DE89 3704 0044 0532 0130 00", EntityType.IBAN),
    ],
)
def test_german_identifiers(
    presidio: PresidioDetector, text: str, value: str, entity: EntityType
) -> None:
    assert (value, entity) in _found(presidio, text)


@pytest.mark.slow
def test_a_postcode_does_not_reach_across_a_line_break(presidio: PresidioDetector) -> None:
    # Payslip (live rehearsal): "40817⏎Eintritt" was read as postcode and town, and the start
    # date lost its label.
    found = _found(presidio, "Personalnummer 40817\nEintritt 01.03.2019\n12345 Musterstadt")
    assert ("40817", EntityType.PERSONALNUMMER) in found
    assert ("12345 Musterstadt", EntityType.ADDRESS) in found
    assert not any("Eintritt" in surface for surface, _ in found)


@pytest.mark.slow
@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Unterschrieben von Frau Bramsiepe, Teamleiterin Personal.", "Bramsiepe"),
        ("Sehr geehrter Herr Ostermeier,", "Ostermeier"),
        ("bei Herrn Dr. Ostermeier", "Ostermeier"),
        ("i. A. Hiltrud Bramsiepe\nTeamleiterin Personal", "Hiltrud Bramsiepe"),
        ("i.V. Wendelin Ostermeier", "Wendelin Ostermeier"),
        ("ppa. Hiltrud Bramsiepe-Ostermeier", "Hiltrud Bramsiepe-Ostermeier"),
    ],
)
def test_a_name_after_a_form_of_address_or_signing_clause(
    presidio: PresidioDetector, text: str, name: str
) -> None:
    # Whatever NER makes of the context; a wider NER span ("Frau Bramsiepe") may cover it.
    spans = [s for s, entity in _found(presidio, text) if entity is EntityType.PERSON]
    assert any(name in s for s in spans), spans
    assert not any("Teamleiterin" in s for s in spans), "a name ends at the line break"


@pytest.mark.slow
def test_dates_are_not_swallowed(presidio: PresidioDetector) -> None:
    text = "Herr Ommerborn hat mir am 3. November 2026 die Kündigung übergeben."
    for surface, _ in _found(presidio, text):
        assert "November" not in surface
        assert "mir am" not in surface


@pytest.mark.slow
def test_person_names(presidio: PresidioDetector) -> None:
    found = _found(presidio, "Mein Kollege Bartholomäus Quintenbrink war dabei.")
    assert ("Bartholomäus Quintenbrink", EntityType.PERSON) in found


def test_replay_finds_recorded_entities() -> None:
    replay = AzureReplayDetector(RECORDING)
    spans = replay.detect("Gestern hat Detlef Ommerborn angerufen.")
    assert [(s.entity_type, s.label) for s in spans if s.entity_type] == [
        (EntityType.PERSON, "Person"),
        (EntityType.PERSON, "Person"),  # "Detlef Ommerborn" and "Ommerborn"
    ]


def test_replay_outage() -> None:
    with pytest.raises(DetectorUnavailable):
        AzureReplayDetector(RECORDING, available=False).detect("x")


def test_replay_recording_is_labelled_honestly() -> None:
    assert (
        "HAND-AUTHORED" in AzureReplayDetector(RECORDING).source
        or "recorded" in AzureReplayDetector(RECORDING).source
    )


def test_azure_chunks_respect_limit_and_offsets() -> None:
    text = ("Wort " * 2500).strip()
    chunks = _chunks(text)
    assert all(len(c) <= 5000 for _, c in chunks)
    assert "".join(c for _, c in chunks) == text
    for base, c in chunks:
        assert text[base : base + len(c)] == c


@pytest.mark.slow
def test_printed_mail_header_passes_the_second_scan(
    presidio: PresidioDetector, vault_store: Any, receipts: Any
) -> None:
    """D3 rehearsal: a printed e-mail failed closed on "Cc" (NER location once the names were
    tokens) and on its date and time (read as a phone number). Synthetic data."""
    from casepal_core.pii import Accepted
    from casepal_pseudo.config import load_generalisation, load_keep_policy
    from casepal_pseudo.pipeline import Pseudonymiser

    text = (
        "Ausdruck aus dem Webmail-Postfach · 04.12.2026 18:42\n"
        "Von: Wendelin Ostermeier <w.ostermeier@quellwind-logistik.example>\n"
        "An: rieke.vandersee@example.com\n"
        "Cc: Hiltrud Bramsiepe <h.bramsiepe@quellwind-logistik.example>\n"
        "Datum: Freitag, 4. Dezember 2026, 17:05\n"
        "Betreff: Ihr Ausscheiden\n"
        "Anhang: Aufhebungsvertrag_Entwurf.pdf (148 KB)\n"
        "Hallo Frau Vandersee, wir bieten Ihnen einen Aufhebungsvertrag an.\n"
    )
    pseudo = Pseudonymiser(
        [presidio], vault_store, receipts, load_keep_policy(), load_generalisation()
    )
    out = pseudo.pseudonymise("case-mail", text)
    assert isinstance(out, Accepted), out
    for value in ("Ostermeier", "Bramsiepe", "vandersee@example.com", "Vandersee"):
        assert value not in out.text
    assert "04.12.2026 18:42" in out.text
    assert "Cc:" in out.text


@pytest.mark.slow
def test_a_form_of_address_without_a_name_is_not_a_person(presidio: PresidioDetector) -> None:
    text = (
        "Sehr geehrte Damen und Herren, die Frau des Kollegen und Herr im Haus. "
        "Sie schrieb, dass Herrn Ostermeiers Entscheidung endgültig sei."
    )
    names = {s for s, entity in _found(presidio, text) if entity is EntityType.PERSON}
    unwanted = ("Herren", "Kollegen", "Haus", "des", "im", "Entscheidung")
    assert not any(w in s for s in names for w in unwanted), names
    # where the name ends the phrase, first name and surname are taken together
    found = _found(presidio, "Anschrift: Frau Hiltrud Bramsiepe, Hafenweg 3")
    assert any("Hiltrud Bramsiepe" in s for s, e in found if e is EntityType.PERSON), found


@pytest.mark.slow
def test_a_noun_at_the_start_of_a_sentence_is_no_name(
    presidio: PresidioDetector, vault_store: Any, receipts: Any
) -> None:
    """Rehearsal: in the OCR text of the dismissal letter NER took "Firmeneigentum" for a
    person, "Beendigungszeitpunkt" for a place and "Lagerleitung" for an organisation (now on
    the keep list). The name between them must still go. Synthetic data."""
    from casepal_core.pii import Accepted
    from casepal_pseudo.config import load_generalisation, load_keep_policy
    from casepal_pseudo.pipeline import Pseudonymiser

    text = (
        "Ihren restlichen Urlaub bitten wir bis zum Beendigungszeitpunkt zu\n"
        "nehmen. Firmeneigentum (Transponder, Sicherheitsschuhe, Scanner MDE-07) geben Sie\n"
        "bitte spätestens am letzten Arbeitstag bei Herrn Weber (Lagerleitung) ab.\n"
    )
    pseudo = Pseudonymiser(
        [presidio], vault_store, receipts, load_keep_policy(), load_generalisation()
    )
    out = pseudo.pseudonymise("case-property", text)
    assert isinstance(out, Accepted), out
    assert "Firmeneigentum (Transponder" in out.text
    assert "bis zum Beendigungszeitpunkt" in out.text
    assert "(Lagerleitung)" in out.text
    assert "Weber" not in out.text


@pytest.mark.slow
def test_the_signature_of_a_letter_is_pseudonymised(
    presidio: PresidioDetector, vault_store: Any, receipts: Any
) -> None:
    """Rehearsal: in the OCR text of the dismissal letter NER missed "i. A. Claudia Sommer" and
    the bare surname above it, and "personal@…" in the letterhead turned "Personal" into an
    e-mail token. Synthetic data."""
    from casepal_core.pii import Accepted
    from casepal_pseudo.config import load_generalisation, load_keep_policy
    from casepal_pseudo.pipeline import Pseudonymiser

    text = (
        "Quellwind Logistik Nord GmbH\n"
        "Hafenweg 12 · 21079 Hamburg · personal@quellwind-logistik.example\n"
        "Kündigung Ihres Arbeitsverhältnisses\n"
        "hiermit kündigen wir das mit Ihnen bestehende Arbeitsverhältnis ordentlich.\n"
        "Arbeitsmittel (Transponder, Sicherheitsschuhe) geben Sie bitte am letzten Arbeitstag ab.\n"
        "Für Ihren weiteren beruflichen Weg wünschen wir Ihnen alles Gute.\n"
        "Mit freundlichen Grüßen\n"
        "Bramsiepe\n"
        "i. A. Hiltrud Bramsiepe\n"
        "Teamleiterin Personal\n"
    )
    pseudo = Pseudonymiser(
        [presidio], vault_store, receipts, load_keep_policy(), load_generalisation()
    )
    out = pseudo.pseudonymise("case-letter", text)
    assert isinstance(out, Accepted), out
    assert "Bramsiepe" not in out.text
    assert "Hiltrud" not in out.text
    assert "Teamleiterin Personal" in out.text
    assert "i. A. [PERSON_" in out.text
