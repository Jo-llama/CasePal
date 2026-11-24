"""Test doubles for code outside casepal_llm. Only test code may import this module
(architecture test)."""

from casepal_llm.backends.base import WireEmbeddingRequest, WireToolCall
from casepal_llm.backends.mock import MockStep, ScriptedBackend, hashed_embedding

__all__ = [
    "MockStep",
    "ScriptedBackend",
    "WireEmbeddingRequest",
    "WireToolCall",
    "hashed_embedding",
]
