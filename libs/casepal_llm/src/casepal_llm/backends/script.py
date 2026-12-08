"""A script for the mock model: a local demo that runs without any model endpoint (ADR-0015).

The script file (TOML, synthetic content only) holds the intake questions in order, one prepared
assessment per point of law and the replies around them. The responder reads only what the
request already carries, so the rest of the system runs unchanged: tool calls are verified,
facts stored, deadlines computed and citations checked as with a real model.

Only the mock provider uses it, and the mock is refused when deployed (settings).
"""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any

from casepal_core.prompts import PromptRegistry
from casepal_llm.backends.base import WireRequest, WireToolCall
from casepal_llm.backends.mock import MockStep

FIELDS = ("obersatz", "voraussetzungen", "subsumtion", "ergebnis", "konfidenz", "offene_fragen")
CONFIDENCE = ("hoch", "mittel", "niedrig")
MAX_VALUE_CHARS = 2000
_ISSUE = re.compile(r"## Prüfungspunkt: ([^\n]+)")
_DONT_KNOW = re.compile(r"\bwei(ß|ss) ich nicht\b", re.IGNORECASE)


@dataclass(frozen=True)
class Question:
    key: str
    ask: str
    document: str | None = None
    also: tuple[str, ...] = ()  # follow-up points the answer covers, recorded with it


@dataclass(frozen=True)
class DemoScript:
    opening: str
    document_reply: str
    document_first: str  # documents dropped before the client said anything
    closing: str
    note: str
    questions: tuple[Question, ...]
    assessments: dict[str, dict[str, str]]  # by the issue's title
    fallback: dict[str, str]


def load_script(path: Path) -> DemoScript:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    questions = tuple(
        Question(q["key"], q["ask"].strip(), q.get("document"), tuple(q.get("also", ())))
        for q in data["questions"]
    )
    if len({q.key for q in questions}) != len(questions):
        raise ValueError("a question key appears twice")
    assessments = {a["title"]: _assessment(a) for a in data.get("assessments", [])}
    return DemoScript(
        opening=data["opening"].strip(),
        document_reply=data["document_reply"].strip(),
        document_first=data["document_first"].strip(),
        closing=data["closing"].strip(),
        note=data.get("note", "").strip(),
        questions=questions,
        assessments=assessments,
        fallback=_assessment(data["fallback"]),
    )


def _assessment(entry: dict[str, Any]) -> dict[str, str]:
    fields = {f: str(entry[f]).strip() for f in FIELDS}
    if fields["konfidenz"] not in CONFIDENCE:
        raise ValueError(f"konfidenz must be one of {CONFIDENCE}")
    return fields


class ScriptResponder:
    """Turns a wire request into the scripted step; see ``ScriptedBackend.responder``."""

    def __init__(self, script: DemoScript, prompts: PromptRegistry) -> None:
        self._script = script
        self._prompts = prompts
        self._by_key = {q.key: q for q in script.questions}
        self._ids = count(1)

    def _text(self, name: str) -> str:
        return self._prompts.get(name).text.strip()

    def __call__(self, request: WireRequest) -> MockStep:
        if request.purpose == "analysis_issue":
            return self._assess(request)
        # The agent ends each round with the code's directive (a system message); the script
        # follows its own question order, so it reads the last message before that.
        messages = [m for m in request.messages if m.get("role") != "system"]
        last = messages[-1] if messages else {}
        messages = request.messages
        content = str(last.get("content") or "")
        if last.get("role") == "tool":
            return MockStep(text=self._question(messages))
        if self._text("intake_record_check") in content:
            return MockStep()  # the script records every answer it understood
        if self._text("document_check_task") in content:
            return MockStep()  # reading a page: nothing to say to the client
        if self._text("document_check_first") in content:
            return MockStep(text=self._script.document_first)
        if self._text("document_check_reply") in content:
            return MockStep(text=f"{self._script.document_reply} {self._question(messages)}")
        return self._answer(messages, content)

    # ---- intake -------------------------------------------------------------------------

    def _answer(self, messages: list[dict[str, Any]], content: str) -> MockStep:
        asked = self._asked(messages)
        open_keys = self._open(messages)
        calls: list[WireToolCall] = []
        if asked is not None and asked in open_keys:
            answer = self._client_text(content)
            certainty = "unbekannt" if _DONT_KNOW.search(answer) else "sicher"
            for key in (asked, *self._by_key[asked].also):
                calls.append(
                    self._call(
                        "record_fact",
                        {"key": key, "value": answer[:MAX_VALUE_CHARS], "certainty": certainty},
                    )
                )
            upcoming = next((k for k in open_keys if k != asked), None)
            document = self._by_key[upcoming].document if upcoming else None
            if document:
                calls.append(self._call("request_document", {"checklist_key": document}))
        if calls:
            return MockStep(tool_calls=tuple(calls))
        return MockStep(text=self._question(messages))

    def _question(self, messages: list[dict[str, Any]]) -> str:
        """The first open question; the opening before the first one, the closing at the end."""
        upcoming = next(iter(self._open(messages)), None)
        if upcoming is None:
            return self._script.closing
        ask = self._by_key[upcoming].ask
        if not any(m.get("role") == "assistant" and m.get("content") for m in messages):
            return f"{self._script.opening} {ask}"
        return ask

    def _asked(self, messages: list[dict[str, Any]]) -> str | None:
        """The key of the question in the last thing the assistant said to the client."""
        for m in reversed(messages):
            if m.get("role") == "assistant" and m.get("content"):
                said = str(m["content"])
                return next((q.key for q in self._script.questions if q.ask in said), None)
        return None

    def _open(self, messages: list[dict[str, Any]]) -> list[str]:
        """Scripted keys still to ask, in script order: the missing required points the agent's
        state lists, and optional points that have no recorded fact yet (the state lists only
        required ones, so the severance offer would otherwise never be asked)."""
        facts_header = self._text("state_facts_header")
        header, end = self._text("state_open_header"), self._text("state_documents_header")
        separator = self._prompts.get("separator").text
        for m in messages:
            text = str(m.get("content") or "")
            if m.get("role") == "system" and header in text:
                facts = text.split(facts_header, 1)[-1].split(header, 1)[0]
                recorded = {line.split(separator, 1)[0].strip() for line in facts.splitlines()}
                section = text.split(header, 1)[1].split(end, 1)[0]
                listed = {line.strip() for line in section.splitlines()}
                return [
                    q.key
                    for q in self._script.questions
                    if q.key in listed or q.key not in recorded
                ]
        return []

    def _client_text(self, content: str) -> str:
        start, end = self._text("data_block_open"), self._text("data_block_close")
        if start in content:
            content = content.split(start, 1)[1]
        return content.split(end, 1)[0].strip()

    def _call(self, name: str, arguments: dict[str, str]) -> WireToolCall:
        arguments_json = json.dumps(arguments, ensure_ascii=False)
        return WireToolCall(f"demo-{next(self._ids)}", name, arguments_json)

    # ---- analysis -----------------------------------------------------------------------

    def _assess(self, request: WireRequest) -> MockStep:
        system = "\n".join(
            str(m.get("content") or "") for m in request.messages if m.get("role") == "system"
        )
        found = _ISSUE.search(system)
        fields = dict(
            self._script.assessments.get(found.group(1).strip(), self._script.fallback)
            if found
            else self._script.fallback
        )
        if self._script.note:
            fields["offene_fragen"] = f"{fields['offene_fragen']}\n{self._script.note}".strip()
        return MockStep(tool_calls=(self._call("gutachten", fields),))
