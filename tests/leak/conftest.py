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


@pytest.fixture
def leak_guard(
    llm: LLMClient, recording: RecordingBackend, planted: list[str]
) -> Iterator[LLMClient]:
    yield llm
    recording.assert_no_leaks(planted)
