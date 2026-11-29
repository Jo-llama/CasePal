"""The leak detector itself must catch near-misses, or the leak suite proves nothing."""

from __future__ import annotations

import pytest

from casepal_llm.interceptor import find_leaks


def _leaks(text: str, planted: list[str]) -> list[str]:
    return [leak.planted for leak in find_leaks([("test", text)], planted)]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Jolanthe Brückner-Hasselbach", "Jolanthe Brückner-Hasselbach"),
        ("JOLANTHE BRUECKNER-HASSELBACH", "Jolanthe Brückner-Hasselbach"),
        ("Frau Brueckner hat angerufen", "Jolanthe Brückner-Hasselbach"),
        ("Frau Bruckner hat angerufen", "Jolanthe Brückner-Hasselbach"),
        ("Hasselbach", "Jolanthe Brückner-Hasselbach"),
        ("IBAN DE89370400440532013000", "DE89 3704 0044 0532 0130 00"),
        ("IBAN de89-3704-0044-0532-0130-00", "DE89 3704 0044 0532 0130 00"),
        ("Tel. 0151 98765432", "+49 151 98765432"),
        ("Tel. 0151/987 654 32", "+49 151 98765432"),
        ("bei der Quellwind GmbH", "Quellwind Logistik Nord GmbH"),
        ("mail an info@quellwind-logistik.example", "quellwind-logistik.example"),
        ("Steuer-ID 86095742719", "86 095 742 719"),
    ],
)
def test_detects_variants(text: str, value: str) -> None:
    assert _leaks(text, [value]) == [value]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("[PERSON_1] arbeitet bei [ARBEITGEBER_1] GmbH", "Quellwind Logistik Nord GmbH"),
        ("Kündigung am 3. November 2026", "Jolanthe Brückner-Hasselbach"),
        ("Hasselbacher Straße", "Jolanthe Brückner-Hasselbach"),  # word boundary
    ],
)
def test_no_false_positive_on_pseudonymised_text(text: str, value: str) -> None:
    assert _leaks(text, [value]) == []


def test_corpus_raw_message_is_detected(corpus: dict[str, object], planted: list[str]) -> None:
    leaks = _leaks(str(corpus["raw_message"]), planted)
    assert "Jolanthe Brückner-Hasselbach" in leaks
    assert "DE89 3704 0044 0532 0130 00" in leaks
    assert "+49 151 98765432" in leaks


def test_corpus_pseudonymised_message_is_clean(
    corpus: dict[str, object], planted: list[str]
) -> None:
    assert _leaks(str(corpus["pseudonymised_message"]), planted) == []


def test_log_content_ignores_generated_fields_only() -> None:
    from casepal_llm.interceptor import log_content

    line = (
        '{"event": "x", "timestamp": "2026-11-24T13:21:07.912Z", '
        '"request_id": "fa80081052204ff88d4dafbccba4ff95", '
        '"case_id": "4cc5af28-c53d-473f-95bf-485f7f00f9a5", "status": "Ommerborn"}'
    )
    content = log_content(line)
    assert _leaks(content, ["21079"]) == []  # the timestamp would match without filtering
    assert _leaks(content, ["Detlef Ommerborn"]) == ["Detlef Ommerborn"]  # data fields are kept
    assert _leaks(log_content("not json 21079"), ["21079"]) == ["21079"]
