"""Leak suite (M4): the synthetic corpus as a multi-turn conversation through the real intake
agent, gate, pseudonymiser (Presidio + de_core_news_lg + Azure replay) and vault.

The scripted model echoes what it receives into ``record_fact`` calls, so the stored facts, the
rebuilt state, the restored history and tool results all travel back to the model in later turns
— every one of those requests is checked by the interceptor. Target: 0 leaks.
"""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.agent.agent import Delta, IntakeAgent, MessageBlocked
from casepal_api.agent.template_prompts import register_all
from casepal_api.db import Base as AppBase
from casepal_api.db import Case, SqlReviewQueue, StaffUser
from casepal_api.gate import IntakeGate
from casepal_api.templates import TemplateRegistry
from casepal_core.logging import configure_logging
from casepal_core.pii import Accepted, EntityType, FailClosed, RoleLabel
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_llm import LLMClient
from casepal_llm.interceptor import RecordingBackend, find_leaks, log_content
from casepal_llm.testing import MockStep, ScriptedBackend, WireToolCall
from casepal_pseudo.config import load_generalisation, load_keep_policy
from casepal_pseudo.detectors.azure_language import AzureReplayDetector
from casepal_pseudo.pipeline import Pseudonymiser
from casepal_vault.store import VaultStore

pytestmark = [pytest.mark.leak, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[2]
CORPUS = json.loads((REPO / "tests/leak/corpus/messages.json").read_text(encoding="utf-8"))
RECORDING = REPO / "services/pseudonymizer/recordings/azure_pii_corpus.json"


def planted_values() -> list[str]:
    exclude = set(CORPUS["planted_exclude_words"])
    out: list[str] = []
    for item in CORPUS["structured"]:
        if item["entity_type"] == "ADDRESS":
            for part in item["value"].split(","):
                words = [w for w in part.split() if w not in exclude]
                if words:
                    out.append(" ".join(words))
        else:
            out.append(item["value"])
    return out + list(CORPUS["planted_extra"])


@dataclass
class AsyncAdapter:
    inner: Pseudonymiser

    async def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed:
        return await asyncio.to_thread(self.inner.pseudonymise, case_id, text)


def echo_responder(request: Any) -> MockStep:
    """After a tool result: a short reply that uses a token. Otherwise: record what came in."""
    # The agent ends each round with the code's directive (system); answer what came before.
    last = [m for m in request.messages if m["role"] != "system"][-1]
    if last["role"] == "tool":
        return MockStep(text="Danke, notiert. Hat [VORGESETZTER_1] das unterschrieben?")
    content = str(last.get("content") or "")[-500:]
    return MockStep(
        tool_calls=(
            WireToolCall(
                id=f"c-{uuid.uuid4().hex[:8]}",
                name="record_fact",
                arguments=json.dumps({"key": "sonstiges", "value": content, "certainty": "sicher"}),
            ),
        )
    )


@pytest.fixture
def app_engine() -> Engine:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    AppBase.metadata.create_all(engine)
    return engine


@pytest.mark.parametrize(
    "structured", [True, False], ids=["with_structured_capture", "detectors_only"]
)
async def test_conversation_does_not_leak(
    structured: bool,
    presidio: Any,
    app_engine: Engine,
    vault_store: VaultStore,
    receipts: ReceiptKey,
    prompts: PromptRegistry,
    mock_backend: ScriptedBackend,
    recording: RecordingBackend,
    llm: LLMClient,
) -> None:
    mock_backend.responder = echo_responder
    stream = io.StringIO()
    configure_logging(stream=stream)

    sessions: sessionmaker[Session] = sessionmaker(app_engine, expire_on_commit=False)
    case_id = "case-leak-agent-" + ("s" if structured else "d")
    with sessions.begin() as s:
        s.add(StaffUser(id="u1", entra_oid="lawyer-1"))
        s.add(
            Case(
                id=case_id,
                reference="2026/LEAK",
                template_id="kuendigung",
                template_version=2,
                created_by="u1",
            )
        )
    if structured:
        for item in CORPUS["structured"]:
            role = RoleLabel(item["role"]) if item["role"] else None
            vault_store.register(case_id, EntityType(item["entity_type"]), item["value"], role)

    templates = TemplateRegistry()
    register_all(prompts, templates)
    pseudo = Pseudonymiser(
        [presidio, AzureReplayDetector(RECORDING)],
        vault_store,
        receipts,
        load_keep_policy(),
        load_generalisation(),
    )
    gate = IntakeGate(AsyncAdapter(pseudo), vault_store, SqlReviewQueue(sessions))
    agent = IntakeAgent(sessions, gate, llm, prompts, templates, vault_store)

    blocked = 0
    visible: list[str] = []
    for item in CORPUS["messages"]:
        async for event in agent.turn(case_id, "inv-1", item["text"]):
            if isinstance(event, MessageBlocked):
                blocked += 1
            elif isinstance(event, Delta):
                visible.append(event.text)

    planted = planted_values()
    assert recording.request_count >= 2 * (len(CORPUS["messages"]) - blocked)
    recording.assert_no_leaks(planted)  # every request: prompts, state, history, tool results
    assert find_leaks([("logs", log_content(stream.getvalue()))], planted) == []
    label = "structured" if structured else "detectors"
    print(f"\n[agent/{label}] blocked {blocked}/{len(CORPUS['messages'])}")
    if structured:
        # The client's own view is re-identified (this is display only — never sent to the model).
        assert "Detlef Ommerborn" in "".join(visible)
