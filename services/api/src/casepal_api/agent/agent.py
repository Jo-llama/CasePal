"""One intake turn: client message → gate → model (streamed) → tools → stored, re-identified.

* The model only ever receives prompts, pseudonymised text and its own earlier output — all
  restored from storage with their receipts and re-verified by the LLM wrapper.
* Tool calls are validated against the template; anything else is rejected and never executed.
* Re-identification happens only on the way to the client (and only for the client's own case).
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.agent.locks import CaseLocks, InProcessCaseLocks
from casepal_api.agent.reidentify import StreamReidentifier, reidentify
from casepal_api.agent.template_prompts import CERTAINTIES, CLIENT_SOURCES
from casepal_api.agent.tools import MAX_VALUE_CHARS, RECORD_FACT, REQUEST_DOCUMENT, tool_specs
from casepal_api.db import Case, Document, DocumentRequest, Fact, Message
from casepal_api.gate import Blocked, IntakeGate
from casepal_api.templates import CaseTemplate, TemplateRegistry
from casepal_core.logging import get_logger
from casepal_core.prompts import PromptRegistry, TrustedPrompt
from casepal_core.sealed import ModelOutput, Provenance, VerifiedPseudonymisedText, restore
from casepal_llm import (
    ChatMessage,
    ChatRequest,
    LLMClient,
    Part,
    Role,
    StreamDone,
    TextDelta,
    ToolCall,
)
from casepal_vault.policy import Principal, PrincipalKind

_log = get_logger("agent")

HISTORY_LIMIT = 40
MAX_TOOL_ROUNDS = 3
# what a tool call is answered with (prompts/de)
OK, REJECTED, REJECTED_NOT_ASKED = "tool_ok", "tool_rejected", "tool_rejected_not_asked"
# The code names at most this many open points for each answer to the client (ADR-0027).
POINTS_PER_ANSWER = 2
ACCUMULATING_KEYS = frozenset({"sonstiges", "rechtsfrage_mandant"})
# A reply that says something was noted ("habe ich erfasst") in a turn that recorded no fact gets
# one silent round to record it (D3 rehearsal: the works council answer was lost that way).
_CLAIMS_NOTED = re.compile(
    r"\b(festgehalten|notiert|erfasst|gespeichert|aufgenommen|vermerkt|dokumentiert)\b",
    re.IGNORECASE,
)


@dataclass
class _RoundStats:
    facts: int = 0
    said: str = ""


class _TokenInfo(Protocol):
    @property
    def token(self) -> str: ...


class AgentVault(Protocol):
    """What the agent needs from the vault for the client's view (sync; run in a thread)."""

    def tokens(self, case_id: str) -> Sequence[_TokenInfo]: ...

    def reveal(
        self, case_id: str, tokens: Sequence[str], principal: Principal
    ) -> dict[str, str]: ...


# ---- events sent to the client ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Delta:
    text: str  # re-identified


@dataclass(frozen=True, slots=True)
class MessageBlocked:
    message_key: str


@dataclass(frozen=True, slots=True)
class DocumentRequested:
    key: str
    label: str
    reason: str


@dataclass(frozen=True, slots=True)
class TurnDone:
    summary_ready: bool


AgentEvent = Delta | MessageBlocked | DocumentRequested | TurnDone


@dataclass(frozen=True, slots=True)
class FactSource:
    """Provenance of facts recorded in a round (brief §3)."""

    kind: str  # message | document
    message_id: str | None = None
    document_id: str | None = None
    page: int | None = None
    # message: the points the previous answer asked about (only these can be "unbekannt")
    asked: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class DocumentToRead:
    """A ready document's pseudonymised pages, for the cross-check."""

    document_id: str
    checklist_key: str | None
    pages: Sequence[tuple[int, VerifiedPseudonymisedText]]


def _replaces(source: FactSource, old: Fact) -> bool:
    """A new fact replaces an earlier one of the same key only from the same side: the person's
    account replaces their earlier account; a document's reading replaces that document's earlier
    reading. What a document says never replaces what the person said, nor the other way round."""
    if source.kind == "document":
        return old.source_kind == "document" and old.source_document_id == source.document_id
    return old.source_kind in CLIENT_SOURCES


class IntakeAgent:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        gate: IntakeGate,
        llm: LLMClient,
        prompts: PromptRegistry,
        templates: TemplateRegistry,
        vault: AgentVault,
        *,
        on_fact: Callable[[str, str], object] | None = None,
        locks: CaseLocks | None = None,
    ) -> None:
        self._on_fact = on_fact  # (case_id, key) after a fact is stored, e.g. deadline alert
        self._sessions = sessions
        self._gate = gate
        self._llm = llm
        self._prompts = prompts
        self._templates = templates
        self._vault = vault
        self._locks: CaseLocks = locks or InProcessCaseLocks()

    # ---- helpers ------------------------------------------------------------------------

    def template_for(self, case_id: str) -> CaseTemplate:
        with self._sessions() as s:
            case = s.get(Case, case_id)
        template = self._templates.get(case.template_id) if case else None
        if template is None:
            raise LookupError("case or template not found")
        return template

    def _p(self, name: str) -> TrustedPrompt:
        return self._prompts.get(name)

    def _next_seq(self, s: Session, case_id: str) -> int:
        return (
            int(
                s.scalar(
                    select(func.coalesce(func.max(Message.seq), 0)).where(
                        Message.case_id == case_id
                    )
                )
                or 0
            )
            + 1
        )

    def current_facts(self, case_id: str) -> list[Fact]:
        with self._sessions() as s:
            return list(
                s.scalars(
                    select(Fact)
                    .where(Fact.case_id == case_id, Fact.superseded_by.is_(None))
                    .order_by(Fact.created_at)
                )
            )

    @staticmethod
    def _answered(facts: Sequence[Fact]) -> set[str]:
        """Keys the person has answered. A document's statement alone does not answer a point:
        the person is still asked (their account may differ, e.g. on the works council)."""
        return {f.key for f in facts if f.source_kind in CLIENT_SOURCES}

    @classmethod
    def open_points(
        cls,
        facts: Sequence[Fact],
        template: CaseTemplate,
        doc_types: Mapping[str, str | None] | None = None,
    ) -> list[str]:
        """Required points not yet answered, follow-ups included once the answers call for
        them. A point is answered by the client, or settled by a document of a type the template
        names for it (``settled_by``: the letter shows its signer); ``doc_types`` maps document
        ids to the type code found. Where the client answered the earlier point, only the
        client's answer counts for a follow-up (one they did not know triggers nothing); where
        not yet, a document's statement does, and the follow-up is put to the client to confirm
        (an offer's deadline found only in an e-mail)."""
        types = doc_types or {}
        own = cls._answered(facts)
        settled = {
            f.key
            for f in facts
            if f.source_kind == "document"
            and (spec := template.fact(f.key)) is not None
            and types.get(f.source_document_id or "") in spec.settled_by
        }
        values: dict[str, list[str]] = {}
        for f in facts:
            is_own = f.source_kind in CLIENT_SOURCES
            if f.certainty != "unbekannt" and is_own == (f.key in own):
                values.setdefault(f.key, []).append(f.value)
        return template.open_points(own | settled, values)

    def _doc_types(self, case_id: str) -> dict[str, str | None]:
        with self._sessions() as s:
            rows = s.execute(
                select(Document.id, Document.doc_type).where(Document.case_id == case_id)
            )
            return {i: t for i, t in rows}

    def _open(self, case_id: str, template: CaseTemplate) -> list[str]:
        return self.open_points(self.current_facts(case_id), template, self._doc_types(case_id))

    def summary_ready(self, case_id: str, template: CaseTemplate) -> bool:
        if not self._open(case_id, template):
            return True
        return self._agent_rounds(case_id) >= template.max_rounds

    def _client_has_spoken(self, case_id: str) -> bool:
        with self._sessions() as s:
            first = s.scalar(
                select(Message.id)
                .where(
                    Message.case_id == case_id,
                    Message.sender == "client",
                    Message.status == "accepted",
                )
                .limit(1)
            )
        return first is not None

    def _last_asked(self, case_id: str) -> frozenset[str]:
        """The points the latest answer to the client was planned to ask about."""
        with self._sessions() as s:
            asked = s.scalar(
                select(Message.asked)
                .where(Message.case_id == case_id, Message.sender == "agent")
                .order_by(Message.seq.desc())
                .limit(1)
            )
        return frozenset((asked or "").split())

    def _agent_rounds(self, case_id: str) -> int:
        with self._sessions() as s:
            return int(
                s.scalar(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.case_id == case_id, Message.sender == "agent")
                )
                or 0
            )

    async def client_mapping(self, case_id: str, invitation_id: str) -> dict[str, str]:
        """Real values for the client's own view (audited in the vault)."""
        infos = await asyncio.to_thread(self._vault.tokens, case_id)
        tokens = [str(i.token) for i in infos]
        if not tokens:
            return {}
        principal = Principal(PrincipalKind.CLIENT_SESSION, invitation_id)
        return await asyncio.to_thread(self._vault.reveal, case_id, tokens, principal)

    # ---- request building ---------------------------------------------------------------

    @staticmethod
    def _type_name(template: CaseTemplate, doc_type: str | None) -> str:
        if doc_type and template.document_type(doc_type):
            return f"doc_type/{template.id}/{doc_type}"
        return "doc_type/other"

    def _state_message(self, case_id: str, template: CaseTemplate) -> ChatMessage:
        parts: list[Part] = [self._p("state_facts_header")]
        facts = self.current_facts(case_id)
        sep, nl = self._p("separator"), self._p("newline")
        if not facts:
            parts += [self._p("none"), nl]
        for f in facts:
            value = restore(f.value_provenance, f.value, case_id, f.value_receipt)
            parts += [
                self._p(f"fact_key/{template.id}/{f.key}"),
                sep,
                self._p(f"certainty/{f.certainty}"),
                sep,
                self._p(f"fact_source/{f.source_kind}"),
                sep,
                value,  # type: ignore[list-item]  # verified by the wrapper
                nl,
            ]
        documented = {f.key for f in facts if f.source_kind == "document"}
        missing = self.open_points(facts, template, self._doc_types(case_id))
        parts.append(self._p("state_open_header"))
        for k in missing:
            parts.append(self._p(f"fact_key/{template.id}/{k}"))
            if k in documented:
                parts.append(self._p("state_open_documented"))
            parts.append(nl)
        if not missing:
            parts += [self._p("none"), nl]
        with self._sessions() as s:
            requested = list(
                s.scalars(
                    select(DocumentRequest.checklist_key).where(DocumentRequest.case_id == case_id)
                )
            )
            uploaded = list(
                s.scalars(
                    select(Document.doc_type)
                    .where(Document.case_id == case_id, Document.status == "ready")
                    .order_by(Document.created_at)
                )
            )
        parts.append(self._p("state_documents_header"))
        parts += [self._p(f"doc/{template.id}/{k}") for k in requested] or [self._p("none"), nl]
        parts.append(self._p("state_uploaded_header"))
        parts += [self._p(self._type_name(template, t)) for t in uploaded] or [
            self._p("none"),
            nl,
        ]
        if self._agent_rounds(case_id) >= template.max_rounds:
            parts.append(self._p("state_rounds_exhausted"))
        return ChatMessage(Role.SYSTEM, tuple(parts))

    def _history(self, case_id: str) -> list[ChatMessage]:
        with self._sessions() as s:
            rows = list(
                s.scalars(
                    select(Message)
                    .where(Message.case_id == case_id, Message.status == "accepted")
                    .order_by(Message.seq.desc())
                    .limit(HISTORY_LIMIT)
                )
            )[::-1]
        out: list[ChatMessage] = []
        for m in rows:
            if m.text is None or m.receipt is None or m.provenance is None:
                continue
            sealed = restore(m.provenance, m.text, case_id, m.receipt)
            if m.sender == "client":
                parts: tuple[Part, ...] = (
                    self._p("data_block_open"),
                    sealed,
                    self._p("data_block_close"),
                )  # type: ignore[assignment]
                out.append(ChatMessage(Role.USER, parts))
            else:
                out.append(ChatMessage(Role.ASSISTANT, (sealed,)))  # type: ignore[arg-type]
        return out

    def _request(
        self,
        case_id: str,
        template: CaseTemplate,
        history: list[ChatMessage],
        pending: list[ChatMessage],
        *,
        planned: Sequence[str] | None = None,
        tools: bool = True,
    ) -> ChatRequest:
        """State is rebuilt every round (new facts); history is fixed at the start of the turn and
        this turn's model rounds travel as ``pending`` (so nothing is sent twice). ``planned``:
        the answer to the client ends with the code's instruction to ask about these points."""
        system = ChatMessage(
            Role.SYSTEM, (self._p("intake_system"), self._p(f"template/{template.id}"))
        )
        directive = (self._next_points(case_id, template, planned),) if planned is not None else ()
        return ChatRequest(
            case_id=case_id,
            purpose="intake_turn",
            messages=(
                system,
                self._state_message(case_id, template),
                *history,
                *pending,
                *directive,
            ),
            tools=tool_specs(template, self._prompts) if tools else (),
            max_output_tokens=800,
        )

    def plan(self, case_id: str, template: CaseTemplate) -> list[str]:
        """The next points to ask, chosen by code (ADR-0027): the first open points of the
        template (``open_points``, follow-ups included), at most ``POINTS_PER_ANSWER``. A document's
        statement does not answer a point (ADR-0025); it is put to the client to confirm."""
        if self._agent_rounds(case_id) >= template.max_rounds:
            return []
        return self._open(case_id, template)[:POINTS_PER_ANSWER]

    def _next_points(
        self, case_id: str, template: CaseTemplate, keys: Sequence[str]
    ) -> ChatMessage:
        if not keys:
            return ChatMessage(Role.SYSTEM, (self._p("intake_next_none"),))
        documented = {f.key for f in self.current_facts(case_id) if f.source_kind == "document"}
        parts: list[Part] = [self._p("intake_next_points")]
        for k in keys:
            parts.append(self._p(f"fact_key/{template.id}/{k}"))
            if k in documented:
                parts.append(self._p("state_open_documented"))
            parts.append(self._p("newline"))
        return ChatMessage(Role.SYSTEM, tuple(parts))

    # ---- tools --------------------------------------------------------------------------

    def _run_tool(
        self, case_id: str, template: CaseTemplate, call: ToolCall, source: FactSource
    ) -> tuple[str, DocumentRequested | None]:
        """Runs a tool call; returns the name of the prompt that answers it (``tool_ok``, or a
        rejection that says why) and a document request to show the client."""
        try:
            args = self._llm.tool_arguments(call, case_id)
        except ValueError:
            return REJECTED, None
        if call.name == RECORD_FACT:
            return self._record_fact(case_id, template, args, source), None
        if call.name == REQUEST_DOCUMENT:
            ok, doc = self._request_document(case_id, template, args, source)
            return (OK if ok else REJECTED), doc
        return REJECTED, None  # unknown tool: never executed

    def _record_fact(
        self,
        case_id: str,
        template: CaseTemplate,
        args: Mapping[str, ModelOutput],
        source: FactSource,
    ) -> str:
        if set(args) != {"key", "value", "certainty"}:
            return REJECTED
        key, value, certainty = args["key"].text, args["value"], args["certainty"].text
        if key not in template.fact_keys or certainty not in CERTAINTIES:
            return REJECTED
        if source.kind == "document" and certainty == "unbekannt":
            return REJECTED  # a document says something or nothing; only the person can not know
        if source.kind == "message" and certainty == "unbekannt" and key not in source.asked:
            # Only a point the client was asked can be one they do not know; a point their
            # message did not mention stays open (it would otherwise count as answered).
            return REJECTED_NOT_ASKED

        if not value.text.strip() or len(value.text) > MAX_VALUE_CHARS:
            return REJECTED
        with self._sessions.begin() as s:
            fact = Fact(
                case_id=case_id,
                key=key,
                value=value.text,
                value_provenance=Provenance.MODEL_OUTPUT.value,
                value_receipt=value.receipt,
                certainty=certainty,
                source_kind=source.kind,
                source_message_id=source.message_id,
                source_document_id=source.document_id,
                source_page=source.page,
            )
            s.add(fact)
            s.flush()
            if key not in ACCUMULATING_KEYS:
                for old in s.scalars(
                    select(Fact).where(
                        Fact.case_id == case_id,
                        Fact.key == key,
                        Fact.superseded_by.is_(None),
                        Fact.id != fact.id,
                    )
                ):
                    if _replaces(source, old):
                        old.superseded_by = fact.id
        _log.info("fact.recorded", case_id=case_id, source=source.kind, status=key)
        if self._on_fact is not None:
            self._on_fact(case_id, key)
        return OK

    def _request_document(
        self,
        case_id: str,
        template: CaseTemplate,
        args: Mapping[str, ModelOutput],
        source: FactSource,
    ) -> tuple[bool, DocumentRequested | None]:
        if set(args) != {"checklist_key"}:
            return False, None
        spec = template.document(args["checklist_key"].text)
        if spec is None:
            return False, None
        with self._sessions.begin() as s:
            exists = s.scalar(
                select(DocumentRequest).where(
                    DocumentRequest.case_id == case_id, DocumentRequest.checklist_key == spec.key
                )
            )
            if exists is None:
                s.add(
                    DocumentRequest(
                        case_id=case_id,
                        checklist_key=spec.key,
                        requested_in_message_id=source.message_id,
                    )
                )
        _log.info("document.requested", case_id=case_id, source=source.kind, status=spec.key)
        # The explanation shown to the client comes from the template, not from the model.
        return True, DocumentRequested(spec.key, spec.label, spec.reason)

    # ---- the turn -----------------------------------------------------------------------

    async def turn(self, case_id: str, invitation_id: str, text: str) -> AsyncIterator[AgentEvent]:
        async with self._locks.hold(case_id):
            async for event in self._turn(case_id, invitation_id, text):
                yield event

    async def _turn(self, case_id: str, invitation_id: str, text: str) -> AsyncIterator[AgentEvent]:
        template = self.template_for(case_id)
        message_id = str(uuid.uuid4())
        outcome = await self._gate.admit(case_id, message_id, text)
        with self._sessions.begin() as s:
            seq = self._next_seq(s, case_id)
            if isinstance(outcome, Blocked):
                s.add(
                    Message(
                        id=message_id,
                        case_id=case_id,
                        seq=seq,
                        sender="client",
                        status="blocked_review",
                    )
                )
            else:
                s.add(
                    Message(
                        id=message_id,
                        case_id=case_id,
                        seq=seq,
                        sender="client",
                        status="accepted",
                        provenance=Provenance.PSEUDONYMISED.value,
                        text=outcome.content.text,
                        receipt=outcome.content.receipt,
                    )
                )
        if isinstance(outcome, Blocked):
            # Fail closed: no model call. The client sees a neutral notice.
            yield MessageBlocked(outcome.message_key)
            yield TurnDone(self.summary_ready(case_id, template))
            return

        mapping = await self.client_mapping(case_id, invitation_id)
        source = FactSource("message", message_id, asked=self._last_asked(case_id))
        stats = _RoundStats()
        async for event in self._rounds(
            case_id, template, self._history(case_id), mapping, source, stats=stats, plan=True
        ):
            yield event
        if stats.facts == 0:
            # Nothing was recorded from this answer: one silent round to check it (the eval
            # harness showed answers lost that way). A reply that claims something was noted
            # gets the sharper reminder.
            claimed = bool(_CLAIMS_NOTED.search(stats.said))
            _log.info("fact.reminder" if claimed else "fact.check", case_id=case_id)
            key = "intake_record_reminder" if claimed else "intake_record_check"
            reminder = ChatMessage(Role.USER, (self._p(key),))
            async for event in self._rounds(
                case_id,
                template,
                [*self._history(case_id), reminder],
                mapping,
                source,
                visible=False,
            ):
                yield event
        yield TurnDone(self.summary_ready(case_id, template))

    async def _rounds(
        self,
        case_id: str,
        template: CaseTemplate,
        history: list[ChatMessage],
        mapping: Mapping[str, str],
        source: FactSource,
        *,
        visible: bool = True,
        stats: _RoundStats | None = None,
        plan: bool = False,
    ) -> AsyncIterator[AgentEvent]:
        """Model rounds with tool execution. ``visible=False``: internal reading (document pages,
        the record reminder) — nothing is streamed to the client or stored as a chat message.
        ``stats`` counts the facts recorded and the text said in these rounds. ``plan``: each round
        ends with the code's directive which open points to ask next."""
        stats = stats if stats is not None else _RoundStats()
        pending: list[ChatMessage] = []
        spoke = False
        for n in range(MAX_TOOL_ROUNDS):
            stream = StreamReidentifier(mapping)
            result = None
            planned = self.plan(case_id, template) if plan else None
            # The client always gets an answer: if nothing was said yet, the last round offers
            # no tools, so the model must write (eval: rejected tool calls used up every round).
            last_word = visible and not spoke and n == MAX_TOOL_ROUNDS - 1
            request = self._request(
                case_id, template, history, pending, planned=planned, tools=not last_word
            )
            async for event in self._llm.stream(request):
                if isinstance(event, TextDelta) and visible:
                    shown = stream.feed(event.text.text)
                    if shown:
                        yield Delta(shown)
                elif isinstance(event, StreamDone):
                    result = event.result
            rest = stream.flush() if visible else ""
            if rest:
                yield Delta(rest)
            if result is None:
                break
            if visible and result.content.text.strip():
                spoke = True
                stats.said += result.content.text + "\n"
                with self._sessions.begin() as s:
                    s.add(
                        Message(
                            case_id=case_id,
                            seq=self._next_seq(s, case_id),
                            sender="agent",
                            status="accepted",
                            provenance=Provenance.MODEL_OUTPUT.value,
                            text=result.content.text,
                            receipt=result.content.receipt,
                            asked=" ".join(planned) if planned else None,
                        )
                    )
            if not result.tool_calls:
                break
            pending.append(
                ChatMessage(Role.ASSISTANT, (result.content,), tool_calls=result.tool_calls)
            )
            for call in result.tool_calls:
                answer, doc = self._run_tool(case_id, template, call, source)
                if answer == OK and call.name == RECORD_FACT:
                    stats.facts += 1
                if doc is not None:
                    yield doc
                pending.append(
                    ChatMessage(
                        Role.TOOL,
                        (self._p(answer),),
                        tool_call_id=call.id,
                    )
                )

    # ---- document cross-check (M5) --------------------------------------------------------

    async def document_turn(
        self,
        case_id: str,
        invitation_id: str,
        document_id: str,
        checklist_key: str | None,
        pages: Sequence[tuple[int, VerifiedPseudonymisedText]],
    ) -> AsyncIterator[AgentEvent]:
        async for event in self.documents_turn(
            case_id, invitation_id, [DocumentToRead(document_id, checklist_key, pages)]
        ):
            yield event

    def _read_from(
        self, case_id: str, template: CaseTemplate, documents: Sequence[DocumentToRead]
    ) -> list[Part]:
        """Per document: its label, then what was read from it, so the answer cannot mix up
        which document said what."""
        facts = self.current_facts(case_id)
        sep, nl = self._p("separator"), self._p("newline")
        parts: list[Part] = [nl]
        for doc in documents:
            parts.append(self._p(self._label_name(template, doc.checklist_key)))
            own = [f for f in facts if f.source_document_id == doc.document_id]
            for f in own:
                value = restore(f.value_provenance, f.value, case_id, f.value_receipt)
                parts += [self._p(f"fact_key/{template.id}/{f.key}"), sep, value, nl]  # type: ignore[list-item]
            if not own:
                parts += [self._p("none"), nl]
        return parts

    @staticmethod
    def _label_name(template: CaseTemplate, checklist_key: str | None) -> str:
        if checklist_key and template.document(checklist_key):
            return f"doc_label/{template.id}/{checklist_key}"
        return "doc_label/other"

    async def documents_turn(
        self, case_id: str, invitation_id: str, documents: Sequence[DocumentToRead]
    ) -> AsyncIterator[AgentEvent]:
        """Read each pseudonymised page of each document (facts get document + page as source),
        then answer the client once. Documents dropped before the client has said anything get a
        short summary and a request to tell what happened; otherwise the answer asks at most two
        questions about contradictions with their account."""
        async with self._locks.hold(case_id):
            template = self.template_for(case_id)
            base = self._history(case_id)
            first = not self._client_has_spoken(case_id)
            for doc in documents:
                label_name = self._label_name(template, doc.checklist_key)
                for page_no, text in doc.pages:
                    page_message = ChatMessage(
                        Role.USER,
                        (
                            self._p("document_check_page"),
                            self._p(label_name),
                            self._p("data_block_open"),
                            text,
                            self._p("data_block_close"),
                            self._p("document_check_task"),
                        ),
                    )
                    async for event in self._rounds(
                        case_id,
                        template,
                        [*base, page_message],
                        {},
                        FactSource("document", document_id=doc.document_id, page=page_no),
                        visible=False,
                    ):
                        yield event
            mapping = await self.client_mapping(case_id, invitation_id)
            task = self._p("document_check_first" if first else "document_check_reply")
            reply = ChatMessage(Role.USER, (task, *self._read_from(case_id, template, documents)))
            only = documents[0].document_id if len(documents) == 1 else None
            async for event in self._rounds(
                case_id,
                template,
                [*base, reply],
                mapping,
                FactSource("document", document_id=only),
            ):
                yield event
            yield TurnDone(self.summary_ready(case_id, template))

    # ---- client view --------------------------------------------------------------------

    def reidentify(self, text: str, mapping: Mapping[str, str]) -> str:
        return reidentify(text, mapping)
