"""Deterministic scripted backend for tests and local development (ADR-0015)."""

from __future__ import annotations

import hashlib
import json
import math
import re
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

DEFAULT_REPLY = "Vielen Dank für Ihre Nachricht."  # claims no note (no fact is recorded)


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
        if request.purpose == "analysis_issue":
            return analysis_mock_step(request)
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
        return [hashed_embedding(text, self.embedding_dim) for text in request.inputs]


_WORD = re.compile(r"\w{3,}", re.UNICODE)


def hashed_embedding(text: str, dim: int) -> list[float]:
    """Deterministic bag-of-words feature hashing, L2-normalised. Texts sharing words are close,
    so local hybrid search behaves plausibly without a model. Not a semantic embedding."""
    vector = [0.0] * dim
    for word in _WORD.findall(text.casefold()):
        digest = hashlib.blake2b(word[:6].encode(), digest_size=8).digest()
        slot = int.from_bytes(digest[:4], "big") % dim
        vector[slot] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0:
        vector[0] = 1.0
        return vector
    return [x / norm for x in vector]


_SOURCE_LABEL = re.compile(r"(?m)^\[Q(\d+)\] ([^\n]+?)(?: \(Stand [^)]*\))?$")


def analysis_mock_step(request: WireRequest) -> MockStep:
    """Local development without a model: a structured, clearly marked placeholder assessment
    that cites the first sources it was given (so citation verification has something to do)."""
    content = "\n".join(str(m.get("content") or "") for m in request.messages)
    labels = [label.strip() for _, label in _SOURCE_LABEL.findall(content)][:2]
    cited = " und ".join(labels) if labels else "die bereitgestellten Quellen"
    args = {
        "obersatz": f"[MOCK] Zu prüfen ist dieser Punkt anhand von {cited}.",
        "voraussetzungen": f"[MOCK] Maßgeblich sind {cited}.",
        "subsumtion": "[MOCK] Kein Modell konfiguriert: hier stünde die Subsumtion.",
        "ergebnis": "[MOCK] Ergebnis offen.",
        "konfidenz": "niedrig",
        "offene_fragen": "[MOCK] Echtes Modell konfigurieren (CASEPAL_LLM_PROVIDER=azure).",
    }
    call = WireToolCall(id="mock-gutachten", name="gutachten", arguments=json.dumps(args))
    return MockStep(tool_calls=(call,))
