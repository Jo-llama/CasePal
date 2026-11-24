"""Test doubles for code outside casepal_llm. Only test code may import this module
(architecture test)."""

from casepal_llm.backends.base import WireToolCall
from casepal_llm.backends.mock import MockStep, ScriptedBackend

__all__ = ["MockStep", "ScriptedBackend", "WireToolCall"]
