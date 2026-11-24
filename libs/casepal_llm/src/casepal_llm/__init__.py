"""The only place casepal calls a language model (ADR-0002).

Import ``LLMClient`` and the request types from here. Backends live in ``casepal_llm.backends``
and must not be imported outside this package (architecture test).
"""

from casepal_llm.client import BoundaryViolation, LLMClient, message
from casepal_llm.factory import build_llm_client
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

__all__ = [
    "BoundaryViolation",
    "ChatMessage",
    "ChatRequest",
    "ChatResult",
    "LLMClient",
    "Part",
    "Role",
    "StreamDone",
    "StreamEvent",
    "TextDelta",
    "ToolCall",
    "ToolSpec",
    "Usage",
    "build_llm_client",
    "message",
]
