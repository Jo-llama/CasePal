"""Leak-suite fixtures.

``leak_guard`` yields an LLMClient whose backend records everything; at teardown the test fails if
any planted value from the synthetic corpus reached the model. Every leak test uses it, so new
code paths are checked simply by driving them through this client.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from casepal_llm import LLMClient
from casepal_llm.interceptor import RecordingBackend
from casepal_vault.policy import TrustedCallerPolicy


@pytest.fixture
def leak_guard(
    llm: LLMClient, recording: RecordingBackend, planted: list[str]
) -> Iterator[LLMClient]:
    yield llm
    recording.assert_no_leaks(planted)


@pytest.fixture
def access_policy() -> TrustedCallerPolicy:
    """The interim policy the services run with until M8 (the api names the principal)."""
    return TrustedCallerPolicy()
