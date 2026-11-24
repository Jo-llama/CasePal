"""Shared pytest fixtures. All data is synthetic (tests/leak/corpus)."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

import pytest

from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_llm import LLMClient
from casepal_llm.backends.mock import ScriptedBackend
from casepal_llm.interceptor import RecordingBackend

REPO_ROOT = Path(__file__).parent
CORPUS = REPO_ROOT / "tests" / "leak" / "corpus" / "planted.json"


@pytest.fixture
def corpus() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(CORPUS.read_text(encoding="utf-8"))
    return data


@pytest.fixture
def planted(corpus: dict[str, Any]) -> list[str]:
    return list(corpus["planted"].values())


@pytest.fixture
def receipts() -> ReceiptKey:
    return ReceiptKey(secrets.token_bytes(32))


@pytest.fixture
def prompts() -> PromptRegistry:
    return PromptRegistry(REPO_ROOT / "prompts")


@pytest.fixture
def mock_backend() -> ScriptedBackend:
    return ScriptedBackend()


@pytest.fixture
def recording(mock_backend: ScriptedBackend) -> RecordingBackend:
    return RecordingBackend(mock_backend)


@pytest.fixture
def llm(recording: RecordingBackend, receipts: ReceiptKey, prompts: PromptRegistry) -> LLMClient:
    return LLMClient(backend=recording, receipts=receipts, prompts=prompts)
