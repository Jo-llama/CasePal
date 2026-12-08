"""The scripted mock: a local-only demo model that follows a script file (ADR-0015).

Requests are built the way the agent and the analysis build them, from the real prompt files, so
the responder recognises exactly what it will see at run time.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from casepal_core.prompts import PromptRegistry
from casepal_core.settings import Settings
from casepal_llm.backends.base import WireRequest
from casepal_llm.backends.mock import ScriptedBackend
from casepal_llm.backends.script import DemoScript, ScriptResponder, load_script
from casepal_llm.factory import build_backend

SCRIPT = """
note = "(Demo)"
opening = "Danke für Ihre Nachricht."
document_reply = "Danke, ich habe die Unterlage gelesen."
document_first = "Danke für Ihre Unterlagen. Was ist passiert?"
closing = "Ich habe alles notiert."

[[questions]]
key = "zugang_datum"
ask = "Wann haben Sie die Kündigung erhalten?"
document = "kuendigungsschreiben"

[[questions]]
key = "betriebsrat"
ask = "Gibt es einen Betriebsrat?"

[[questions]]
key = "abfindungsangebot"
ask = "Wurde Ihnen eine Abfindung angeboten?"

[[assessments]]
title = "Anhörung des Betriebsrats"
obersatz = "O"
voraussetzungen = "V § 102 BetrVG"
subsumtion = "S"
ergebnis = "E"
konfidenz = "mittel"
offene_fragen = "F"

[fallback]
obersatz = "o"
voraussetzungen = "v"
subsumtion = "s"
ergebnis = "e"
konfidenz = "niedrig"
offene_fragen = "f"
"""

FIELDS = {"obersatz", "voraussetzungen", "subsumtion", "ergebnis", "konfidenz", "offene_fragen"}


@pytest.fixture
def script(tmp_path: Path) -> DemoScript:
    path = tmp_path / "script.toml"
    path.write_text(SCRIPT, encoding="utf-8")
    return load_script(path)


@pytest.fixture
def respond(script: DemoScript, prompts: PromptRegistry) -> ScriptResponder:
    return ScriptResponder(script, prompts)


def _p(prompts: PromptRegistry, name: str) -> str:
    return prompts.get(name).text


SCRIPT_KEYS = ["zugang_datum", "betriebsrat", "abfindungsangebot"]


def _state(
    prompts: PromptRegistry, open_keys: list[str], recorded: list[str] | None = None
) -> dict[str, Any]:
    """The agent's state: open = missing required points; ``recorded`` defaults to every
    scripted point that is not open (so an optional point counts as answered)."""
    nl, sep = _p(prompts, "newline"), _p(prompts, "separator")
    if recorded is None:
        recorded = [k for k in SCRIPT_KEYS if k not in open_keys]
    facts = "".join(k + sep + "sicher" + sep + "x" + nl for k in recorded)
    content = (
        _p(prompts, "state_facts_header")
        + (facts or _p(prompts, "none") + nl)
        + _p(prompts, "state_open_header")
        + "".join(k + nl for k in open_keys)
        + _p(prompts, "state_documents_header")
        + _p(prompts, "none")
        + nl
    )
    return {"role": "system", "content": content}


def _client(prompts: PromptRegistry, text: str) -> dict[str, Any]:
    block = _p(prompts, "data_block_open") + text + _p(prompts, "data_block_close")
    return {"role": "user", "content": block}


def _intake(
    prompts: PromptRegistry,
    open_keys: list[str],
    *history: dict[str, Any],
    recorded: list[str] | None = None,
) -> WireRequest:
    state = _state(prompts, open_keys, recorded)
    messages = [{"role": "system", "content": "system"}, state, *history]
    return WireRequest(case_id="c", purpose="intake_turn", messages=messages)


def _calls(step: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(c.name, json.loads(c.arguments)) for c in step.tool_calls]


def test_the_first_message_gets_the_opening_and_the_first_question(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    step = respond(_intake(prompts, ["zugang_datum", "betriebsrat"], _client(prompts, "Hallo")))
    assert step.tool_calls == ()
    assert step.text.startswith("Danke für Ihre Nachricht.")
    assert "Wann haben Sie die Kündigung erhalten?" in step.text


def test_an_answer_is_recorded_for_the_question_asked(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    request = _intake(
        prompts,
        ["zugang_datum", "betriebsrat"],
        _client(prompts, "Hallo"),
        {"role": "assistant", "content": "Danke. Wann haben Sie die Kündigung erhalten?"},
        _client(prompts, "Am 27.11.2026 im Briefkasten."),
    )
    step = respond(request)
    assert step.text == ""
    answer = "Am 27.11.2026 im Briefkasten."
    assert _calls(step) == [
        ("record_fact", {"key": "zugang_datum", "value": answer, "certainty": "sicher"})
    ]


def test_the_next_question_asks_for_its_document_first(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    step = respond(_intake(prompts, ["zugang_datum"], _client(prompts, "Hallo"), _tool_round()))
    # after a tool round the next open question follows; its document was requested with it
    assert "Wann haben Sie die Kündigung erhalten?" in step.text
    first = respond(
        _intake(
            prompts,
            ["betriebsrat", "zugang_datum"],
            _client(prompts, "Hallo"),
            {"role": "assistant", "content": "Gibt es einen Betriebsrat?"},
            _client(prompts, "Ja."),
        )
    )
    assert _calls(first) == [
        ("record_fact", {"key": "betriebsrat", "value": "Ja.", "certainty": "sicher"}),
        ("request_document", {"checklist_key": "kuendigungsschreiben"}),
    ]


def _tool_round() -> dict[str, Any]:
    return {"role": "tool", "content": "ok", "tool_call_id": "demo-1"}


def test_dont_know_is_recorded_as_unknown(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    step = respond(
        _intake(
            prompts,
            ["betriebsrat"],
            {"role": "assistant", "content": "Gibt es einen Betriebsrat?"},
            _client(prompts, "Das weiß ich nicht."),
        )
    )
    assert _calls(step)[0][1]["certainty"] == "unbekannt"


def test_optional_points_are_asked_after_the_required_ones(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    """D3 rehearsal: the state lists only missing required points, so the optional severance
    question was never asked offline and the report had no Abfindung."""
    recorded = ["zugang_datum", "betriebsrat"]
    step = respond(
        _intake(prompts, [], _client(prompts, "Hallo"), _tool_round(), recorded=recorded)
    )
    assert "Wurde Ihnen eine Abfindung angeboten?" in step.text
    answered = respond(
        _intake(
            prompts,
            [],
            {"role": "assistant", "content": "Wurde Ihnen eine Abfindung angeboten?"},
            _client(prompts, "Ja, per E-Mail."),
            recorded=recorded,
        )
    )
    answer = {"key": "abfindungsangebot", "value": "Ja, per E-Mail.", "certainty": "sicher"}
    assert _calls(answered) == [("record_fact", answer)]


def test_when_nothing_is_open_the_closing_follows(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    step = respond(_intake(prompts, [], _client(prompts, "Hallo"), _tool_round()))
    assert step.text == "Ich habe alles notiert."


def test_document_pages_are_read_silently_and_the_reply_asks_on(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    page = {
        "role": "user",
        "content": _p(prompts, "document_check_page")
        + _p(prompts, "data_block_open")
        + "Seite"
        + _p(prompts, "data_block_close")
        + _p(prompts, "document_check_task"),
    }
    silent = respond(_intake(prompts, ["betriebsrat"], page))
    assert silent.text == ""
    assert silent.tool_calls == ()
    reply = respond(
        _intake(
            prompts,
            ["betriebsrat"],
            {"role": "user", "content": _p(prompts, "document_check_reply") + "Unterlage: x"},
        )
    )
    assert reply.text.startswith("Danke, ich habe die Unterlage gelesen.")
    assert "Gibt es einen Betriebsrat?" in reply.text


def test_documents_before_any_words_ask_for_the_story(
    respond: ScriptResponder, prompts: PromptRegistry
) -> None:
    first = {"role": "user", "content": _p(prompts, "document_check_first") + "Unterlage: x"}
    reply = respond(_intake(prompts, ["betriebsrat"], first))
    assert reply.text == "Danke für Ihre Unterlagen. Was ist passiert?"
    assert reply.tool_calls == ()


def _analysis(title: str) -> WireRequest:
    system = f"Du prüfst.\n\n## Prüfungspunkt: {title}\nPrüfungsfrage: ?\n"
    return WireRequest(
        case_id="c",
        purpose="analysis_issue",
        messages=[{"role": "system", "content": system}, {"role": "user", "content": "x"}],
    )


def test_the_assessment_for_the_issue_is_returned_with_the_note(
    respond: ScriptResponder,
) -> None:
    step = respond(_analysis("Anhörung des Betriebsrats"))
    ((name, args),) = _calls(step)
    assert name == "gutachten"
    assert set(args) == FIELDS
    assert args["voraussetzungen"] == "V § 102 BetrVG"
    assert args["offene_fragen"] == "F\n(Demo)"


def test_an_issue_without_a_script_gets_the_fallback(respond: ScriptResponder) -> None:
    ((_, args),) = _calls(respond(_analysis("Massenentlassung")))
    assert args["ergebnis"] == "e"
    assert args["konfidenz"] == "niedrig"


def test_a_script_with_unknown_confidence_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text(SCRIPT.replace('konfidenz = "mittel"', 'konfidenz = "sehr"'), encoding="utf-8")
    with pytest.raises(ValueError, match="konfidenz"):
        load_script(path)


def test_the_mock_provider_follows_the_script_when_one_is_set(tmp_path: Path) -> None:
    path = tmp_path / "script.toml"
    path.write_text(SCRIPT, encoding="utf-8")
    backend = build_backend(Settings(llm_mock_script=str(path)))
    assert isinstance(backend, ScriptedBackend)
    assert isinstance(backend.responder, ScriptResponder)
    plain = build_backend(Settings())
    assert isinstance(plain, ScriptedBackend)
    assert plain.responder is None


def test_a_script_is_refused_with_a_real_model() -> None:
    with pytest.raises(ValueError, match="mock script"):
        Settings(
            llm_provider="azure",
            azure_openai_endpoint="https://example.invalid",
            azure_openai_chat_deployment="chat",
            llm_mock_script="script.toml",
        )
