"""Request and result types of the LLM boundary. Content is only ever a sealed type."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from casepal_core.prompts import TrustedPrompt
from casepal_core.sealed import ModelOutput, VerifiedPseudonymisedText

Part = TrustedPrompt | VerifiedPseudonymisedText | ModelOutput


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool definition. Name, description and schema are code constants, never case data."""

    name: str
    description: TrustedPrompt
    parameters: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: ModelOutput  # JSON text produced by the model


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    parts: tuple[Part, ...]
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChatRequest:
    case_id: str
    purpose: str  # e.g. "intake_turn", "analysis_subsumption" — for logs and cost reporting
    messages: tuple[ChatMessage, ...]
    tools: tuple[ToolSpec, ...] = ()
    max_output_tokens: int = 2000
    temperature: float | None = None


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0


@dataclass(frozen=True, slots=True)
class ChatResult:
    content: ModelOutput
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: ModelOutput


@dataclass(frozen=True, slots=True)
class StreamDone:
    result: ChatResult


StreamEvent = TextDelta | StreamDone
