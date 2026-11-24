"""Logs contain IDs, codes and pseudonyms only — never raw content (brief §2)."""

from __future__ import annotations

import io
import json
import logging
from typing import Any

import pytest

from casepal_core.logging import configure_logging, get_logger


@pytest.fixture
def log_output() -> io.StringIO:
    stream = io.StringIO()
    configure_logging(stream=stream)
    return stream


def _lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_allowed_fields_pass(log_output: io.StringIO) -> None:
    get_logger("test").info(
        "message.accepted", case_id="case-1", pseudonym="[PERSON_1]", count=3, status="ok"
    )
    (line,) = _lines(log_output)
    assert line["event"] == "message.accepted"
    assert line["case_id"] == "case-1"
    assert line["pseudonym"] == "[PERSON_1]"
    assert line["component"] == "test"


def test_planted_values_never_logged(log_output: io.StringIO, planted: list[str]) -> None:
    log = get_logger("test")
    name, iban = planted[0], planted[4]
    # Raw text as the event name
    log.info(f"Nachricht von {name}")
    # Raw text under an unknown key
    log.info("message.received", text=name, body={"iban": iban})
    # Raw text under an allowed key whose pattern it does not match
    log.info("message.received", case_id=name, pseudonym=iban, status=name)
    # Raw text in an exception message
    try:
        raise ValueError(f"invalid IBAN {iban} for {name}")
    except ValueError:
        log.exception("message.failed")
    # Third-party logger with arguments
    logging.getLogger("somelib").warning("user %s has iban %s", name, iban)
    logging.getLogger("somelib").info(f"inline {name}")
    try:
        raise RuntimeError(name)
    except RuntimeError:
        logging.getLogger("somelib").exception("boom")

    output = log_output.getvalue()
    assert output, "expected log output"
    from casepal_llm.interceptor import find_leaks, log_content

    assert find_leaks([("log", log_content(output))], planted) == []
    lines = _lines(log_output)
    assert any(line.get("error_type") == "valueerror" for line in lines)
    assert any("frames" in line for line in lines)
    assert all("Traceback" not in json.dumps(line) for line in lines)


def test_logger_created_before_configuration_is_sanitised(planted: list[str]) -> None:
    early = get_logger("early")  # e.g. a module-level logger
    stream = io.StringIO()
    configure_logging(stream=stream)
    early.info("x.y", text=planted[0])
    assert planted[0] not in stream.getvalue()
    assert '"event": "x.y"' in stream.getvalue()


def test_redacted_keys_are_reported(log_output: io.StringIO) -> None:
    get_logger("test").info("x.y", secret_field="Rohdaten")
    (line,) = _lines(log_output)
    assert line["redacted_keys"] == ["secret_field"]
    assert "Rohdaten" not in log_output.getvalue()
