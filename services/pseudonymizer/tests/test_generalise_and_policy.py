from __future__ import annotations

from datetime import date

import pytest

from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.generalise import generalise

TODAY = date(2026, 11, 24)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Wir sind 5 Mitarbeiter", "Wir sind 5 Mitarbeiter"),  # § 23 KSchG: exact
        ("Wir sind 10 Mitarbeiter", "Wir sind 10 Mitarbeiter"),
        ("Wir sind 11 Beschäftigte", "Wir sind 11 Beschäftigte"),
        ("Wir sind 20 Arbeitnehmer", "Wir sind 20 Arbeitnehmer"),
        ("Wir sind 21 Mitarbeiter", "Wir sind 21–59 Mitarbeiter"),  # § 17 KSchG threshold
        ("Wir sind 59 Mitarbeiter", "Wir sind 21–59 Mitarbeiter"),
        ("Wir sind 60 Mitarbeiter", "Wir sind 60–100 Mitarbeiter"),
        ("Wir sind 101 Mitarbeiter", "Wir sind 101–199 Mitarbeiter"),  # § 106 BetrVG
        ("Wir sind 200 Mitarbeiter", "Wir sind 200–499 Mitarbeiter"),  # § 38 BetrVG
        ("Wir sind 500 Mitarbeiter", "Wir sind 500–999 Mitarbeiter"),
        ("Wir sind 1.250 Mitarbeiter", "Wir sind über 999 Mitarbeiter"),
        ("Ich verdiene 3.450 Euro", "Ich verdiene 3.450 Euro"),  # amounts are kept
    ],
)
def test_headcount_buckets_keep_thresholds(text: str, expected: str) -> None:
    assert generalise(text, load_generalisation(), TODAY).text == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Ich bin geboren am 14.06.1981.", "Ich bin 45 Jahre alt (Geburtsdatum verallgemeinert)."),
        ("geb. 25.11.1980", "45 Jahre alt (Geburtsdatum verallgemeinert)"),
        ("Geburtsdatum: 24.11.1980", "46 Jahre alt (Geburtsdatum verallgemeinert)"),
        ("geboren am 31.02.1980", "[Geburtsdatum verallgemeinert]"),
        ("Kündigung am 14.06.2026", "Kündigung am 14.06.2026"),  # other dates are kept
    ],
)
def test_date_of_birth_becomes_age(text: str, expected: str) -> None:
    assert generalise(text, load_generalisation(), TODAY).text == expected


@pytest.mark.parametrize(
    ("surface", "kept"),
    [
        ("Kündigung", True),
        ("Arbeitsgericht Hamburg", True),
        ("§ 4 KSchG", True),
        ("Meine", True),
        ("Meine Steuer-ID", True),
        ("[PERSON_1]", True),
        ("Herr [PERSON_1]", True),
        ("[PERSON_1] Wiesengrund", False),
        ("Ommerborn", False),
        ("Hamburg-Harburg", False),
        ("21079 Hamburg", False),
        # e-mail header labels in printed mails (NER tags them once the names are tokens)
        ("SV-Nummer", True),
        # payslip lines (NER took "Gesamtbrutto" for a name)
        ("Gesamtbrutto", True),
        ("Gesamtnetto", True),
        ("Cc", True),
        ("Bcc", True),
        ("Betreff", True),
        ("Anhang", True),
        ("Webmail-Postfach", True),
        # a date, with or without a time, is a date, not a phone number
        ("04.12.2026", True),
        ("04.12.2026 18", True),
        ("04.12.2026 18:42", True),
        ("4.12.26, 18:42 Uhr", True),
        ("31.02.2026 18", False),
        ("0151 98765432", False),
        ("04.12.2026 0151 98765432", False),
    ],
)
def test_keep_policy(surface: str, kept: bool) -> None:
    assert load_keep_policy().keeps(surface) is kept
