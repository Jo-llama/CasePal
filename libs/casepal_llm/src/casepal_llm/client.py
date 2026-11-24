"""LLMClient — verifies every part, then talks to the wire backend.

Nothing reaches a backend unless every message part is one of:

* a ``TrustedPrompt`` identical to the registered prompt file,
* a ``VerifiedPseudonymisedText`` or ``ModelOutput`` with a valid receipt for *this* case,
* a ``PublicLegalText`` (scope ``public``) — only in requests whose purpose is listed in
  ``PUBLIC_SOURCE_PURPOSES`` (legal analysis, ADR-0021). The chunks were checked against the
  case dictionary before sealing (``casepal_legal.Retriever.case_sources``).

Verification happens before any network call; a failure raises ``BoundaryViolation``.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from casepal_core.logging import get_logger
from casepal_core.prompts import PromptRegistry, TrustedPrompt
from casepal_core.sealed import (
    PUBLIC_SCOPE,
    ModelOutput,
    PublicLegalText,
    ReceiptKey,
    SealedText,
    VerifiedPseudonymisedText,
)
from casepal_llm.backends.base import (
    Backend,
    WireEmbeddingRequest,
    WireRequest,
    WireResponse,
)
from casepal_llm.types import (
    ChatMessage,
    ChatRequest,
    ChatResult,
    Part,
    Role,
    StreamDone,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)

_log = get_logger("llm")

# Request purposes that may carry public legal sources next to case content (ADR-0021).
PUBLIC_SOURCE_PURPOSES = frozenset({"analysis_issue"})


class BoundaryViolation(Exception):
    """Content that is not provably safe was about to be sent to the model."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LLMClient:
    def __init__(self, backend: Backend, receipts: ReceiptKey, prompts: PromptRegistry) -> None:
        self._backend = backend
        self._receipts = receipts
        self._prompts = prompts

    # ---- verification -------------------------------------------------------------------

    def _part_text(self, part: object, case_id: str, purpose: str = "") -> str:
        if type(part) is PublicLegalText and purpose in PUBLIC_SOURCE_PURPOSES:
            if not self._receipts.verify(part) or part.scope != PUBLIC_SCOPE:
                raise BoundaryViolation("invalid_receipt")
            return part.text
        if type(part) is TrustedPrompt:
            if not self._prompts.is_authentic(part):
                raise BoundaryViolation("prompt_not_registered")
            return part.text
        if isinstance(part, SealedText) and type(part) in (VerifiedPseudonymisedText, ModelOutput):
            if not self._receipts.verify(part):
                raise BoundaryViolation("invalid_receipt")
            if part.scope != case_id:
                raise BoundaryViolation("case_scope_mismatch")
            return part.text
        raise BoundaryViolation("unsealed_content")

    def _wire_message(
        self, message: ChatMessage, case_id: str, purpose: str = ""
    ) -> dict[str, Any]:
        if not isinstance(message.parts, tuple):
            raise BoundaryViolation("unsealed_content")
        content = "".join(self._part_text(p, case_id, purpose) for p in message.parts)
        wire: dict[str, Any] = {"role": message.role.value, "content": content}
        if message.tool_calls:
            if message.role is not Role.ASSISTANT:
                raise BoundaryViolation("tool_calls_on_non_assistant")
            wire["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": self._part_text(tc.arguments, case_id),
                    },
                }
                for tc in message.tool_calls
                if type(tc.arguments) is ModelOutput
            ]
            if len(wire["tool_calls"]) != len(message.tool_calls):
                raise BoundaryViolation("unsealed_content")
        if message.role is Role.TOOL:
            if not message.tool_call_id:
                raise BoundaryViolation("tool_message_without_id")
            wire["tool_call_id"] = message.tool_call_id
        return wire

    def _wire_tool(self, tool: ToolSpec) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": self._part_text(tool.description, ""),
                "parameters": dict(tool.parameters),
                "strict": True,
            },
        }

    def _to_wire(self, request: ChatRequest) -> WireRequest:
        if not request.case_id or request.case_id == PUBLIC_SCOPE:
            raise BoundaryViolation("missing_case_id")
        return WireRequest(
            case_id=request.case_id,
            purpose=request.purpose,
            messages=[
                self._wire_message(m, request.case_id, request.purpose) for m in request.messages
            ],
            tools=[self._wire_tool(t) for t in request.tools],
            max_output_tokens=request.max_output_tokens,
            temperature=request.temperature,
        )

    def _prepare(self, request: ChatRequest) -> WireRequest:
        try:
            return self._to_wire(request)
        except BoundaryViolation as exc:
            _log.error(
                "llm.boundary_violation",
                case_id=request.case_id,
                purpose=request.purpose,
                reason=exc.reason,
            )
            raise

    # ---- results ------------------------------------------------------------------------

    def _result(self, response: WireResponse, case_id: str) -> ChatResult:
        seal = self._receipts.seal_model_output
        return ChatResult(
            content=seal(response.text, case_id),
            tool_calls=tuple(
                ToolCall(id=tc.id, name=tc.name, arguments=seal(tc.arguments, case_id))
                for tc in response.tool_calls
            ),
            usage=Usage(
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                cached_input_tokens=response.cached_input_tokens,
            ),
        )

    def _log_usage(self, request: ChatRequest, result: ChatResult, started: float) -> None:
        _log.info(
            "llm.call",
            case_id=request.case_id,
            purpose=request.purpose,
            provider=self._backend.name.replace(":", "_"),
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            duration_ms=round((time.monotonic() - started) * 1000),
        )

    # ---- public API ---------------------------------------------------------------------

    async def complete(self, request: ChatRequest) -> ChatResult:
        wire = self._prepare(request)
        started = time.monotonic()
        result = self._result(await self._backend.complete(wire), request.case_id)
        self._log_usage(request, result, started)
        return result

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        wire = self._prepare(request)
        started = time.monotonic()
        async for chunk in self._backend.stream(wire):
            if chunk.text_delta:
                yield TextDelta(self._receipts.seal_model_output(chunk.text_delta, request.case_id))
            if chunk.final is not None:
                result = self._result(chunk.final, request.case_id)
                self._log_usage(request, result, started)
                yield StreamDone(result)

    def tool_arguments(self, call: ToolCall, case_id: str) -> dict[str, ModelOutput]:
        """Parse a tool call's JSON arguments; every string field comes back sealed as
        ModelOutput of this case (the model produced it). Non-string fields are rejected:
        tool schemas in CasePal only use strings. Raises ValueError on invalid input."""
        import json

        if type(call.arguments) is not ModelOutput or not self._receipts.verify(call.arguments):
            raise ValueError("unsealed tool arguments")
        if call.arguments.scope != case_id:
            raise ValueError("case scope mismatch")
        data = json.loads(call.arguments.text)
        if not isinstance(data, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in data.items()
        ):
            raise ValueError("tool arguments must be an object of strings")
        return {k: self._receipts.seal_model_output(v, case_id) for k, v in data.items()}

    async def embed(
        self,
        inputs: Sequence[VerifiedPseudonymisedText | PublicLegalText],
        *,
        case_id: str | None = None,
    ) -> Sequence[Sequence[float]]:
        """Embed public legal text (``case_id=None``) or pseudonymised case text."""
        scope = case_id or PUBLIC_SCOPE
        texts: list[str] = []
        for item in inputs:
            expected = PublicLegalText if scope == PUBLIC_SCOPE else VerifiedPseudonymisedText
            if type(item) is not expected:
                raise BoundaryViolation("unsealed_content")
            if not self._receipts.verify(item) or item.scope != scope:
                raise BoundaryViolation("invalid_receipt")
            texts.append(item.text)
        return await self._backend.embed(WireEmbeddingRequest(scope=scope, inputs=texts))


def message(role: Role, *parts: Part) -> ChatMessage:
    """Convenience constructor: ``message(Role.USER, prompt, pseudonymised_text)``."""
    return ChatMessage(role=role, parts=tuple(parts))
