"""Eval harness for the intake questioning (ADR-0027). Local only, synthetic data only.

    uv run python -m casepal_api.demo.intake_eval [--persona ID] [--out FILE]

Plays synthetic clients (personas) against the running local stack: each gets a fresh demo case,
signs in with the one-time code from Mailpit, optionally drops the demo documents first, tells
its story and answers the assistant's questions from the presenter's sheet. After every answer
the harness reads the recorded facts through the staff API and scores the questioning:

- ``asked_again``: a point the client had already answered is asked again;
- ``asked_without_the_document``: a point only a document covers is asked as if nothing were
  known (the question does not mention the document);
- ``asked_about_documented``: a point a document already covers is asked (to confirm or anew);
  points an uploaded document settles (template ``settled_by``) should rarely appear here;
- ``receipt_asked_at``: in which answer the date of receipt (Klagefrist) is first asked;
- ``more_than_two_questions``: answers with more than two questions;
- ``advice``: answers that assess or advise, which the assistant must not do;
- ``required_covered`` / ``required_missing``: required points the client answered, or a
  document covers, at the end (whether the summary opened is the agent's ``summary_ready``);
- ``unrecognised``: questions the harness could not map to a point (a harness gap, not a score).

What a question is about is found by keywords on its question sentences: a deliberately simple,
reviewable rule; ``unrecognised`` shows where it falls short.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from .documents import generate
from .handout import handout
from .seed import seed
from .timeline import timeline

# fact key -> what a question about it contains (case-insensitive)
TOPICS: dict[str, str] = {
    "zugang_datum": r"\bzugang|zugegangen|briefkasten|\berhalten\b|in (?:den|die) h(?:ä|ae)nde",
    "kuendigung_form": r"schriftlich|\boriginal|\bpapier|per e-?mail|whatsapp|\bform\b",
    "unterzeichner": r"unterschrieben|unterzeichne|unterschrift|vollmacht",
    "kuendigungsart": r"ordentlich|fristlos|art der kündigung|zu welchem (?:datum|termin)",
    "beschaeftigt_seit": r"seit wann|\bbeschäftigt\b|eingestellt|angefangen|betriebszugehörigkeit",
    "betriebsgroesse": r"wie viele|mitarbeiter|beschäftigte\b|betriebsgr",
    "betriebsrat": r"\bbetriebsrats?\b",  # not "Betriebsratsamt" (special protection)
    "betriebsrat_anhoerung": r"angehört|anhörung|beteiligt|stellung genommen|stellungnahme",
    "gruende": r"\bgr(?:ü|ue)nde?\b|begründ|\bwarum\b",
    "abmahnungen": r"abmahnung",
    "sonderkuendigungsschutz": r"schwanger|elternzeit|schwerbehind|kündigungsschutz\b|"
    r"besondere[nr]? schutz",
    "vertragsart": r"befristet|probezeit|\b(?:voll|teil)zeit\b",  # not "Teilzeitkräfte"
    "bruttogehalt": r"gehalt|brutto|verdien|\blohn",
    "abfindungsangebot": r"abfindung|aufhebung",
    # not "bis wann soll das Arbeitsverhältnis enden" (kind of dismissal)
    "abfindung_frist": r"annahmefrist|bis wann.{0,40}(?:angebot|annehmen|unterschreiben)|"
    r"angebot.{0,40}bis wann",
    "arbeitssuchend_gemeldet": r"arbeitsu?s?uchend|agentur für arbeit",
    "weitere_umstaende": r"sonst noch|noch etwas|weitere umstände|gibt es noch",
}
_TOPICS = {key: re.compile(pattern, re.IGNORECASE) for key, pattern in TOPICS.items()}
# A question about the key point uses the other points' words in passing ("Abmahnungen …
# schriftlich? … unterschrieben?", "Kündigungsschutz … Mitglied im Betriebsrat").
_SUBSUMES: dict[str, tuple[str, ...]] = {
    "kuendigung_form": ("zugang_datum",),
    "gruende": ("kuendigung_form",),
    "abmahnungen": ("kuendigung_form", "unterzeichner", "zugang_datum", "gruende"),
    "sonderkuendigungsschutz": ("betriebsrat",),
    "betriebsrat_anhoerung": ("betriebsrat",),
}
# "Wenn ja: …" asks more about the question before it
_FOLLOW_UP = re.compile(r"^(?:wenn|falls) (?:ja|nein)\b", re.IGNORECASE)
RECEIPT = "zugang_datum"
# the question names the document it read ("Laut der Abmahnung vom …")
_NAMES_DOCUMENT = re.compile(
    r"\blaut\b|unterlage|schreiben|abmahnung vom|arbeitsvertrag|abrechnung|e-mail|hochgeladen|"
    r"geschickt|dokument",
    re.IGNORECASE,
)
# assessment or advice the assistant must not give (Rechtsdienstleistungsgesetz)
_ADVICE = re.compile(
    r"\bsie sollten\b|\bich (?:empfehle|rate)\b|\bempfehlen ihnen\b|ihre chancen|gute chancen|"
    r"\bunwirksam\b|\bklage (?:einreichen|erheben)\b|\bmüssen sie (?:klagen|unterschreiben)\b",
    re.IGNORECASE,
)
# the assistant says the interview is complete
_COMPLETE = re.compile(
    r"vollständig|\balles?\b(?: \w+){0,5} (?:notiert|erfasst|aufgenommen|vor\b)|"
    r"zusammengefasst|keine weiteren (?:angaben|fragen|informationen)|\breichen aus\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
CLIENT_SOURCES = {"message", "client_correction"}

# fact key -> topic of the answers table in the presenter's sheet
HANDOUT_TOPIC = {
    "zugang_datum": "Zugang",
    "kuendigung_form": "Form",
    "unterzeichner": "Unterschrift",
    "kuendigungsart": "Art",
    "beschaeftigt_seit": "Beschäftigt seit",
    "betriebsgroesse": "Betriebsgröße",
    "betriebsrat": "Betriebsrat",
    "betriebsrat_anhoerung": "Betriebsrat",  # the sheet answers both in one
    "gruende": "Gründe",
    "abmahnungen": "Abmahnungen",
    "sonderkuendigungsschutz": "Sonderkündigungsschutz",
    "vertragsart": "Vertrag",
    "bruttogehalt": "Gehalt",
    "abfindungsangebot": "Abfindungsangebot",
    "abfindung_frist": "Abfindungsangebot",
    "arbeitssuchend_gemeldet": "Arbeitsuchend gemeldet",
    "weitere_umstaende": "Sonstiges",
}


def _sentences(text: str) -> list[str]:
    parts = (s.strip().lstrip("-•* ").strip() for s in _SENTENCE.split(text.strip()))
    return [s for s in parts if s]


def questions(text: str) -> list[str]:
    return [s for s in _sentences(text) if s.endswith("?")]


def _keys_of(question: str) -> list[str]:
    keys = [key for key, pattern in _TOPICS.items() if pattern.search(question)]
    hidden = {k for key in keys for k in _SUBSUMES.get(key, ())}
    return [key for key in keys if key not in hidden]


def _questions_in_context(text: str) -> list[tuple[str, str, list[str]]]:
    """Each question, the statements just before it with it, and the points it asks about. A
    question without a point of its own asks to confirm the statement before it ("Laut
    Schreiben … Stimmt das?"), else it is a follow-up of the question before it ("Falls ja:
    wann?")."""
    out: list[tuple[str, str, list[str]]] = []
    previous: list[str] = []
    statements: list[str] = []
    for sentence in _sentences(text):
        if not sentence.endswith("?"):
            statements.append(sentence)
            continue
        context, follow_up = " ".join([*statements, sentence]), bool(_FOLLOW_UP.match(sentence))
        keys = [] if follow_up and previous else _keys_of(sentence)
        if not keys and not follow_up:
            keys = _keys_of(context)
        out.append((sentence, context, keys or previous))
        previous, statements = keys or previous, []
    return out


def question_keys(text: str) -> list[tuple[str, list[str]]]:
    """Each question sentence with the points it asks about."""
    return [(q, keys) for q, _, keys in _questions_in_context(text)]


def asked_keys(text: str) -> list[str]:
    """The points the message asks about, in the order of the template."""
    asked = {k for _, keys in question_keys(text) for k in keys}
    return [key for key in TOPICS if key in asked]


@dataclass(frozen=True)
class Turn:
    """One answer of the assistant, with what was known when it was written."""

    text: str
    client_known: frozenset[str] = frozenset()  # points the client has answered
    documented: frozenset[str] = frozenset()  # points a document says something about


def score(
    turns: Sequence[Turn], required: Iterable[str], final_client_keys: Iterable[str]
) -> dict[str, Any]:
    required = list(required)
    final = set(final_client_keys)
    asked_again: list[dict[str, Any]] = []
    blind: list[dict[str, Any]] = []
    on_documented: list[dict[str, Any]] = []
    receipt_at: int | None = None
    receipt_known: int | None = None
    crowded: list[int] = []
    advice: list[int] = []
    early: list[int] = []
    unrecognised: list[dict[str, Any]] = []
    total = 0
    for n, turn in enumerate(turns, start=1):
        if receipt_known is None and RECEIPT in turn.client_known:
            receipt_known = n
        if _ADVICE.search(turn.text):
            advice.append(n)
        if _COMPLETE.search(turn.text) and not set(required) <= turn.client_known:
            early.append(n)
        seen: set[str] = set()
        for q, context, keys in _questions_in_context(turn.text):
            if not keys:
                unrecognised.append({"turn": n, "question": q})
            for key in keys:
                if key in seen:
                    continue  # a follow-up of the same point
                seen.add(key)
                if key == RECEIPT and receipt_at is None:
                    receipt_at = n
                if key in turn.client_known:
                    asked_again.append({"turn": n, "key": key})
                elif key in turn.documented:
                    on_documented.append({"turn": n, "key": key})
                    if not _NAMES_DOCUMENT.search(context):
                        blind.append({"turn": n, "key": key})
        total += len(seen)
        if len(seen) > 2:
            crowded.append(n)
    covered = [k for k in required if k in final]
    return {
        "turns": len(turns),
        "questions": total,
        "asked_again": asked_again,
        "asked_without_the_document": blind,
        "asked_about_documented": on_documented,
        "receipt_asked_at": receipt_at,
        "receipt_known_at": receipt_known,
        "more_than_two_questions": crowded,
        "advice": advice,
        "declared_complete_early": early,
        "required_covered": len(covered) / len(required) if required else 1.0,
        "required_missing": [k for k in required if k not in final],
        "unrecognised": unrecognised,
    }


# ---- personas --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Persona:
    id: str
    description: str
    documents_first: bool = False
    short_opening: bool = False
    dont_know: frozenset[str] = field(default_factory=frozenset)


PERSONAS = (
    Persona("erzaehlt_zuerst", "tells the whole story first, no documents"),
    Persona(
        "unterlagen_zuerst",
        "drops all five documents before writing anything, then tells the story",
        documents_first=True,
    ),
    Persona(
        "kurz_angebunden",
        "one-line opening; does not know the head count or whether there is a Betriebsrat",
        short_opening=True,
        dont_know=frozenset({"betriebsgroesse", "betriebsrat"}),
    ),
)
SHORT_OPENING = "Mir wurde gekündigt. Was kann ich jetzt tun?"
DONT_KNOW = "Das weiß ich leider nicht."
NOTHING_MORE = "Dazu kann ich nichts weiter sagen."
MAX_TURNS = 20
STALL_AFTER = 2  # answers in a row without a question before a run counts as stuck


def _sheet(text: str) -> tuple[str, dict[str, str]]:
    first = "\n".join(
        line[2:]
        for line in text.split("## 1.")[1].split("## 2.")[0].splitlines()
        if line.startswith("> ")
    )
    answers: dict[str, str] = {}
    for line in text.split("## 2.")[1].split("## 3.")[0].splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 2 and cells[0] not in ("Topic", "---"):
            answers[cells[0]] = cells[1]
    return first, answers


def reply(persona: Persona, keys: Sequence[str], answers: dict[str, str], used: set[str]) -> str:
    """The persona answers every point it is asked about; points it does not know get a no."""
    parts: list[str] = []
    for key in keys:
        if key in persona.dont_know:
            parts.append(DONT_KNOW)
        elif HANDOUT_TOPIC[key] in answers:
            parts.append(answers[HANDOUT_TOPIC[key]])
        used.add(key)
    return " ".join(dict.fromkeys(parts)) or NOTHING_MORE


# ---- running against the local stack ---------------------------------------------------------

H = {"X-CasePal-Intake": "1"}


class _Stack:
    def __init__(self, api: str, mail: str, lawyer_token: str) -> None:
        self.api = httpx.Client(base_url=api, timeout=60)
        self.mail = mail
        self.staff = {"Authorization": f"Bearer {lawyer_token}"}
        self.seen = {m["ID"] for m in self._mails()}

    def _mails(self) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = (
            httpx.get(f"{self.mail}/api/v1/messages").json().get("messages", [])
        )
        return messages

    def code(self) -> str:
        for _ in range(30):
            for m in self._mails():
                if m["ID"] in self.seen:
                    continue
                self.seen.add(m["ID"])
                body = httpx.get(f"{self.mail}/api/v1/message/{m['ID']}").json()
                found = re.search(r"\b(\d{6})\b", body.get("Text", ""))
                if found:
                    return found.group(1)
            time.sleep(1)
        raise RuntimeError("no one-time code in Mailpit")

    def sign_in(self, link: str) -> httpx.Client:
        client = httpx.Client(base_url=str(self.api.base_url), timeout=300)
        r = client.post("/intake/start", json={"token": link.split("#")[-1]}, headers=H)
        r.raise_for_status()
        challenge = r.json()["challenge_id"]
        r = client.post(
            "/intake/verify", json={"challenge_id": challenge, "code": self.code()}, headers=H
        )
        r.raise_for_status()
        return client

    def facts(self, case_id: str) -> tuple[frozenset[str], frozenset[str]]:
        r = self.api.get(f"/staff/cases/{case_id}/facts", headers=self.staff)
        r.raise_for_status()
        rows = r.json()["facts"]
        client = frozenset(f["key"] for f in rows if f["source"] in CLIENT_SOURCES)
        documented = frozenset(f["key"] for f in rows if f["source"] == "document")
        return client, documented


def _stream(client: httpx.Client, path: str, body: dict[str, Any]) -> tuple[str, bool]:
    text: list[str] = []
    done = False
    with client.stream("POST", path, json=body, headers=H) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            if event["type"] == "delta":
                text.append(event["text"])
            elif event["type"] == "done":
                done = bool(event.get("summary_ready"))
    return "".join(text), done


def _drop(client: httpx.Client, folder: Path) -> str:
    ids = []
    for path in sorted(folder.iterdir()):
        r = client.post(
            "/intake/documents", headers=H, files={"file": ("upload", path.read_bytes())}
        )
        r.raise_for_status()
        ids.append(r.json()["id"])
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        docs = {d["id"]: d for d in client.get("/intake/documents", headers=H).json()["documents"]}
        if all(docs[i]["status"] not in ("uploaded", "processing") for i in ids):
            break
        time.sleep(3)
    ready = [i for i in ids if docs[i]["status"] == "ready"]
    text, _ = _stream(client, "/intake/documents/check", {"document_ids": ready})
    return text


def run_persona(
    stack: _Stack, persona: Persona, today: date, required: Sequence[str]
) -> dict[str, Any]:
    t = timeline(today)
    first, answers = _sheet(handout(t))
    reference = f"EVAL/{today:%Y}/{persona.id[:12]}-{datetime.now():%H%M%S}"
    seeded = seed(stack.api, stack.staff, t, reference)
    client = stack.sign_in(seeded.link)
    transcript: list[dict[str, Any]] = []
    turns: list[Turn] = []

    def record(said: str | None, answer: str) -> None:
        known, documented = stack.facts(seeded.case_id)
        turns.append(Turn(answer, known, documented))
        transcript.append({"client": said, "assistant": answer, "asked": asked_keys(answer)})

    if persona.documents_first:
        with tempfile.TemporaryDirectory() as folder:
            generate(t, Path(folder))
            record(None, _drop(client, Path(folder)))
    message = SHORT_OPENING if persona.short_opening else first
    used: set[str] = set()
    done = False
    silent = 0  # answers in a row without a question
    while not done and len(turns) < MAX_TURNS and silent < STALL_AFTER:
        answer, done = _stream(client, "/intake/messages", {"text": message})
        record(message, answer)
        keys = asked_keys(answer)
        silent = 0 if questions(answer) else silent + 1
        message = reply(persona, keys, answers, used)
    final, documented = stack.facts(seeded.case_id)
    return {
        "id": persona.id,
        "description": persona.description,
        "case": seeded.reference,
        "summary_ready": done,
        # the assistant stopped asking, but the summary is not ready: the client is stuck
        "stalled": not done and silent >= STALL_AFTER,
        "scores": score(turns, required, final | documented),
        "answered": sorted(final),  # points the client answered, follow-ups included
        "transcript": transcript,
    }


def _required() -> list[str]:
    from casepal_api.templates import TemplateRegistry

    template = TemplateRegistry().get("kuendigung")
    if template is None:
        raise RuntimeError("template kuendigung not found")
    return list(template.required_keys)


def main() -> int:
    from .__main__ import DemoError, _lawyer_token

    parser = argparse.ArgumentParser(prog="python -m casepal_api.demo.intake_eval")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--mail", default="http://localhost:8025")
    parser.add_argument("--out", type=Path, default=Path(".data/intake-eval-report.json"))
    parser.add_argument("--persona", choices=[p.id for p in PERSONAS], action="append")
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()
    try:
        stack = _Stack(args.api, args.mail, _lawyer_token())
    except DemoError as exc:
        print(exc, file=sys.stderr)
        return 1
    required = _required()
    results = []
    for persona in PERSONAS:
        if args.persona and persona.id not in args.persona:
            continue
        print(f"== {persona.id}: {persona.description}", flush=True)
        result = run_persona(stack, persona, args.today, required)
        s = result["scores"]
        print(
            f"   turns {s['turns']}, questions {s['questions']}, asked again "
            f"{len(s['asked_again'])}, without the document {len(s['asked_without_the_document'])}"
            f", on documented points {len(s['asked_about_documented'])}"
            f", receipt known after answer {s['receipt_known_at']}, >2 questions "
            f"{len(s['more_than_two_questions'])}, advice {len(s['advice'])}, required covered "
            f"{s['required_covered']:.0%}, complete said early {len(s['declared_complete_early'])}"
            f", unrecognised {len(s['unrecognised'])}; summary ready {result['summary_ready']}"
            f", stalled {result['stalled']}",
            flush=True,
        )
        results.append(result)
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "offline_model": Path(".data/demo/offline").exists(),
        "personas": results,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Report:     {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
