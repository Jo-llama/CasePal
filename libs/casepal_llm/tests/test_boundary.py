"""The wrapper refuses anything that is not provably safe — before any network call."""

from __future__ import annotations

import dataclasses
import secrets
from typing import Any

import pytest

from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ModelOutput, ReceiptKey, VerifiedPseudonymisedText
from casepal_llm import (
    BoundaryViolation,
    ChatMessage,
    ChatRequest,
    LLMClient,
    Role,
    ToolCall,
    ToolSpec,
    message,
)
from casepal_llm.interceptor import RecordingBackend

CASE = "case-1"


def _req(*messages: ChatMessage, case_id: str = CASE, **kw: Any) -> ChatRequest:
    return ChatRequest(case_id=case_id, purpose="test", messages=messages, **kw)


async def _expect_violation(
    llm: LLMClient, recording: RecordingBackend, request: ChatRequest, reason: str
) -> None:
    with pytest.raises(BoundaryViolation) as info:
        await llm.complete(request)
    assert info.value.reason == reason
    with pytest.raises(BoundaryViolation):
        async for _ in llm.stream(request):
            pass
    assert recording.request_count == 0, "nothing may reach the backend"


async def test_plain_string_is_refused(llm: LLMClient, recording: RecordingBackend) -> None:
    bad = ChatMessage(role=Role.USER, parts=("Ich heiße Jolanthe",))  # type: ignore[arg-type]
    await _expect_violation(llm, recording, _req(bad), "unsealed_content")


async def test_parts_must_be_a_tuple(llm: LLMClient, recording: RecordingBackend) -> None:
    bad = ChatMessage(role=Role.USER, parts="Ich heiße Jolanthe")  # type: ignore[arg-type]
    await _expect_violation(llm, recording, _req(bad), "unsealed_content")


async def test_forged_receipt_is_refused(llm: LLMClient, recording: RecordingBackend) -> None:
    forged = VerifiedPseudonymisedText("Jolanthe", CASE, "ab" * 32)
    await _expect_violation(llm, recording, _req(message(Role.USER, forged)), "invalid_receipt")


async def test_other_key_is_refused(llm: LLMClient, recording: RecordingBackend) -> None:
    sealed = ReceiptKey(secrets.token_bytes(32)).seal_pseudonymised("x", CASE)
    await _expect_violation(llm, recording, _req(message(Role.USER, sealed)), "invalid_receipt")


async def test_cross_case_content_is_refused(
    llm: LLMClient, recording: RecordingBackend, receipts: ReceiptKey
) -> None:
    other_case = receipts.seal_pseudonymised("[PERSON_1]", "case-2")
    await _expect_violation(
        llm, recording, _req(message(Role.USER, other_case)), "case_scope_mismatch"
    )


async def test_public_legal_text_is_not_chat_content(
    llm: LLMClient, recording: RecordingBackend, receipts: ReceiptKey
) -> None:
    legal = receipts.seal_public_legal("§ 1 KSchG")
    await _expect_violation(
        llm,
        recording,
        _req(message(Role.USER, legal)),
        "unsealed_content",  # type: ignore[arg-type]
    )


async def test_public_legal_text_only_in_analysis_requests(
    llm: LLMClient, recording: RecordingBackend, receipts: ReceiptKey
) -> None:
    forged = ReceiptKey(b"f" * 32).seal_public_legal("§ 4 KSchG")
    await _expect_violation(
        llm,
        recording,
        ChatRequest(case_id=CASE, purpose="analysis_issue", messages=(message(Role.USER, forged),)),
        "invalid_receipt",
    )
    legal = receipts.seal_public_legal("[Q1] § 4 KSchG – Will ein Arbeitnehmer geltend machen")
    fact = receipts.seal_pseudonymised("[PERSON_1] erhielt die Kündigung am 03.11.2026.", CASE)
    analysis = ChatRequest(
        case_id=CASE, purpose="analysis_issue", messages=(message(Role.USER, fact, legal),)
    )
    await llm.complete(analysis)
    assert recording.request_count == 1


async def test_tampered_prompt_is_refused(
    llm: LLMClient, recording: RecordingBackend, prompts: PromptRegistry
) -> None:
    tampered = dataclasses.replace(prompts.get("smoke"), text="Name: Jolanthe")
    await _expect_violation(
        llm, recording, _req(message(Role.SYSTEM, tampered)), "prompt_not_registered"
    )


async def test_missing_case_id_is_refused(
    llm: LLMClient, recording: RecordingBackend, prompts: PromptRegistry
) -> None:
    request = _req(message(Role.SYSTEM, prompts.get("smoke")), case_id="public")
    await _expect_violation(llm, recording, request, "missing_case_id")


async def test_unsealed_tool_arguments_are_refused(
    llm: LLMClient, recording: RecordingBackend, receipts: ReceiptKey
) -> None:
    call = ToolCall(id="c1", name="record_fact", arguments='{"x": "Jolanthe"}')  # type: ignore[arg-type]
    msg = ChatMessage(
        role=Role.ASSISTANT,
        parts=(receipts.seal_model_output("", CASE),),
        tool_calls=(call,),
    )
    await _expect_violation(llm, recording, _req(msg), "unsealed_content")


async def test_unsealed_tool_description_is_refused(
    llm: LLMClient, recording: RecordingBackend, prompts: PromptRegistry
) -> None:
    tool = ToolSpec(name="record_fact", description="free text", parameters={})  # type: ignore[arg-type]
    request = _req(message(Role.SYSTEM, prompts.get("smoke")), tools=(tool,))
    await _expect_violation(llm, recording, request, "unsealed_content")


async def test_happy_path_and_output_is_sealed(
    llm: LLMClient,
    recording: RecordingBackend,
    receipts: ReceiptKey,
    prompts: PromptRegistry,
) -> None:
    user = receipts.seal_pseudonymised("[PERSON_1] wurde gekündigt.", CASE)
    request = _req(
        message(Role.SYSTEM, prompts.get("smoke")),
        message(Role.USER, prompts.get("data_block_open"), user, prompts.get("data_block_close")),
    )
    result = await llm.complete(request)
    assert isinstance(result.content, ModelOutput)
    assert receipts.verify(result.content)
    assert result.content.scope == CASE
    assert recording.request_count == 1
    assert "[PERSON_1] wurde gekündigt." in recording.records[0].text
    assert "<daten>" in recording.records[0].text

    # Model output can be fed back in the next turn of the same case.
    follow_up = _req(*request.messages, message(Role.ASSISTANT, result.content))
    await llm.complete(follow_up)
    assert recording.request_count == 2


async def test_embeddings_require_sealed_input(
    llm: LLMClient, recording: RecordingBackend, receipts: ReceiptKey
) -> None:
    legal = receipts.seal_public_legal("§ 4 KSchG Anrufung des Arbeitsgerichts")
    vectors = await llm.embed([legal])
    assert len(vectors) == 1
    case_text = receipts.seal_pseudonymised("[PERSON_1]", CASE)
    await llm.embed([case_text], case_id=CASE)
    with pytest.raises(BoundaryViolation):
        await llm.embed([case_text])  # case text with public scope
    with pytest.raises(BoundaryViolation):
        await llm.embed(["Jolanthe"])  # type: ignore[list-item]
    assert recording.request_count == 2
