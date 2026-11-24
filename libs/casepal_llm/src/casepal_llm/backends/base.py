"""Wire format: plain strings and dicts, exactly what would be sent to the model provider.

Only ``LLMClient`` builds wire requests, after verifying every part. The leak interceptor wraps
a backend and therefore sees precisely what would leave the process.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class WireToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class WireRequest:
    case_id: str
    purpose: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] = field(default_factory=list)
    max_output_tokens: int = 2000
    temperature: float | None = None


@dataclass(frozen=True, slots=True)
class WireResponse:
    text: str
    tool_calls: list[WireToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class WireChunk:
    """Either a text delta or (last chunk) the complete response."""

    text_delta: str | None = None
    final: WireResponse | None = None


@dataclass(frozen=True, slots=True)
class WireEmbeddingRequest:
    scope: str
    inputs: list[str]


class Backend(Protocol):
    name: str

    async def complete(self, request: WireRequest) -> WireResponse: ...

    def stream(self, request: WireRequest) -> AsyncIterator[WireChunk]: ...

    async def embed(self, request: WireEmbeddingRequest) -> Sequence[Sequence[float]]: ...
