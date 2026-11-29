"""Shared pytest fixtures. All data is synthetic (tests/leak/corpus)."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_llm import LLMClient
from casepal_llm.backends.mock import ScriptedBackend
from casepal_llm.interceptor import RecordingBackend
from casepal_vault.crypto import LocalKeyProvider
from casepal_vault.policy import InMemoryAuditSink, StaticAccessPolicy
from casepal_vault.store import VaultStore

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


@pytest.fixture(scope="session")
def presidio() -> Any:
    """One German spaCy/Presidio instance per test session (loading takes several seconds)."""
    from casepal_pseudo.detectors.presidio_de import PresidioDetector

    return PresidioDetector()


# ---- vault ------------------------------------------------------------------------------


@pytest.fixture
def vault_engine() -> Engine:
    from casepal_vault.models import Base

    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def audit_sink() -> InMemoryAuditSink:
    return InMemoryAuditSink()


@pytest.fixture
def access_policy() -> StaticAccessPolicy:
    return StaticAccessPolicy()


@pytest.fixture
def vault_store(
    vault_engine: Engine, audit_sink: InMemoryAuditSink, access_policy: StaticAccessPolicy
) -> VaultStore:
    return VaultStore(
        sessionmaker(vault_engine, expire_on_commit=False),
        LocalKeyProvider(secrets.token_bytes(32)),
        secrets.token_bytes(32),
        access_policy,
        audit_sink,
    )
