from __future__ import annotations

from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_llm import ChatRequest, LLMClient, Role, StreamDone, TextDelta, message
from casepal_llm.backends.base import WireToolCall
from casepal_llm.backends.mock import MockStep, ScriptedBackend
from casepal_llm.interceptor import RecordingBackend

CASE = "case-1"


def _client(backend: ScriptedBackend, receipts: ReceiptKey, prompts: PromptRegistry) -> LLMClient:
    return LLMClient(backend=RecordingBackend(backend), receipts=receipts, prompts=prompts)


def _request(prompts: PromptRegistry) -> ChatRequest:
    return ChatRequest(
        case_id=CASE, purpose="test", messages=(message(Role.SYSTEM, prompts.get("smoke")),)
    )


async def test_script_then_default(receipts: ReceiptKey, prompts: PromptRegistry) -> None:
    backend = ScriptedBackend(
        script=[
            MockStep(
                text="",
                tool_calls=(WireToolCall("t1", "record_fact", '{"key": "zugang_datum"}'),),
            )
        ]
    )
    llm = _client(backend, receipts, prompts)
    first = await llm.complete(_request(prompts))
    assert first.tool_calls[0].name == "record_fact"
    assert receipts.verify(first.tool_calls[0].arguments)
    second = await llm.complete(_request(prompts))
    assert second.content.text.startswith("Vielen Dank")


async def test_stream_splits_pseudonym_tokens(
    receipts: ReceiptKey, prompts: PromptRegistry
) -> None:
    backend = ScriptedBackend(script=[MockStep(text="Danke, [PERSON_1].")], chunk_size=3)
    llm = _client(backend, receipts, prompts)
    deltas: list[str] = []
    done = None
    async for event in llm.stream(_request(prompts)):
        if isinstance(event, TextDelta):
            assert receipts.verify(event.text)
            deltas.append(event.text.text)
        elif isinstance(event, StreamDone):
            done = event
    assert "".join(deltas) == "Danke, [PERSON_1]."
    assert not any("[PERSON_1]" in d for d in deltas), "tokens must arrive split in this test"
    assert done is not None
    assert done.result.content.text == "Danke, [PERSON_1]."
