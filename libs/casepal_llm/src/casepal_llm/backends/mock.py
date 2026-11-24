"""Deterministic scripted backend for tests and local development (ADR-0015)."""

from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from dataclasses import dataclass, field

from casepal_llm.backends.base import (
    WireChunk,
    WireEmbeddingRequest,
    WireRequest,
    WireResponse,
    WireToolCall,
)

DEFAULT_REPLY = "Vielen Dank. Ich habe Ihre Angaben notiert."


@dataclass(frozen=True, slots=True)
class MockStep:
    text: str = ""
    tool_calls: tuple[WireToolCall, ...] = ()


Responder = Callable[[WireRequest], MockStep]


@dataclass
class ScriptedBackend:
    """Returns scripted steps in order; when the script is empty, uses ``responder`` or a default.

    ``chunk_size`` controls how text is split when streaming. A small value (default 3) makes sure
    callers handle pseudonym tokens that are split across chunks.
    """

    script: Iterable[MockStep] = ()
    responder: Responder | None = None
    chunk_size: int = 3
    embedding_dim: int = 8
    name: str = "mock"
    _queue: deque[MockStep] = field(init=False)

    def __post_init__(self) -> None:
        self._queue = deque(self.script)

    def _next(self, request: WireRequest) -> MockStep:
        if self._queue:
            return self._queue.popleft()
        if self.responder is not None:
            return self.responder(request)
        return MockStep(text=DEFAULT_REPLY)

    @staticmethod
    def _response(step: MockStep, request: WireRequest) -> WireResponse:
        prompt_chars = sum(len(str(m.get("content") or "")) for m in request.messages)
        return WireResponse(
            text=step.text,
            tool_calls=list(step.tool_calls),
            input_tokens=prompt_chars // 4,
            output_tokens=len(step.text) // 4,
        )

    async def complete(self, request: WireRequest) -> WireResponse:
        return self._response(self._next(request), request)

    async def stream(self, request: WireRequest) -> AsyncIterator[WireChunk]:
        step = self._next(request)
        for i in range(0, len(step.text), self.chunk_size):
            yield WireChunk(text_delta=step.text[i : i + self.chunk_size])
        yield WireChunk(final=self._response(step, request))

    async def embed(self, request: WireEmbeddingRequest) -> Sequence[Sequence[float]]:
        vectors: list[list[float]] = []
        for text in request.inputs:
            digest = hashlib.sha256(text.encode()).digest()
            vectors.append([b / 255.0 for b in digest[: self.embedding_dim]])
        return vectors
