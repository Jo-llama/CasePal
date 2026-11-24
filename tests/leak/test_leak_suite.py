"""Leak suite v0 (M1): proves the guard works end to end through the real wrapper.

From M2 on, every pipeline (chat turn, document, analysis) gets scenarios here that start from the
corpus *raw* inputs and go through the real pseudonymiser. Target: 0 leaks.
"""

from __future__ import annotations

from typing import Any

import pytest

from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_llm import ChatRequest, LLMClient, Role, message
from casepal_llm.interceptor import RecordingBackend

pytestmark = pytest.mark.leak


def _turn(prompts: PromptRegistry, receipts: ReceiptKey, case_id: str, text: str) -> ChatRequest:
    content = receipts.seal_pseudonymised(text, case_id)
    return ChatRequest(
        case_id=case_id,
        purpose="intake_turn",
        messages=(
            message(Role.SYSTEM, prompts.get("smoke")),
            message(
                Role.USER, prompts.get("data_block_open"), content, prompts.get("data_block_close")
            ),
        ),
    )


async def test_pseudonymised_turn_does_not_leak(
    leak_guard: LLMClient,
    prompts: PromptRegistry,
    receipts: ReceiptKey,
    corpus: dict[str, Any],
) -> None:
    request = _turn(prompts, receipts, corpus["case_id"], corpus["pseudonymised_message"])
    await leak_guard.complete(request)
    async for _ in leak_guard.stream(request):
        pass


async def test_guard_catches_a_pseudonymiser_bug(
    llm: LLMClient,
    recording: RecordingBackend,
    prompts: PromptRegistry,
    receipts: ReceiptKey,
    corpus: dict[str, Any],
    planted: list[str],
) -> None:
    """Simulates a pseudonymiser that seals raw text: the wrapper accepts it (receipt is valid),
    so the interceptor is the last line of defence and must fail the test."""
    request = _turn(prompts, receipts, corpus["case_id"], corpus["raw_message"])
    await llm.complete(request)
    with pytest.raises(AssertionError, match="planted value"):
        recording.assert_no_leaks(planted)
    leaked = {leak.planted for leak in recording.find_leaks(planted)}
    assert {
        "Jolanthe Brückner-Hasselbach",
        "Quellwind Logistik Nord GmbH",
        "Detlef Ommerborn",
        "DE89 3704 0044 0532 0130 00",
        "+49 151 98765432",
        "P-47110815",
    } <= leaked


async def test_guard_checks_embeddings(
    llm: LLMClient,
    recording: RecordingBackend,
    receipts: ReceiptKey,
    corpus: dict[str, Any],
    planted: list[str],
) -> None:
    raw = receipts.seal_pseudonymised(corpus["raw_message"], corpus["case_id"])
    await llm.embed([raw], case_id=corpus["case_id"])
    assert recording.find_leaks(planted)
