from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))  # tests import the fakes module

from fakes import GII, NEURIS, OLDP, FakeSources

from casepal_core.sealed import ReceiptKey
from casepal_legal.config import GiiConfig, GiiLaw, NeurisConfig, OldpConfig
from casepal_legal.http import PoliteClient
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.ingest import Ingestor, LegalEmbedder, MemoryStateStore
from casepal_llm import LLMClient

DIM = 8  # the root mock backend's embedding size


class NoSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def fake() -> FakeSources:
    return FakeSources()


@pytest.fixture
def sleeps() -> NoSleep:
    return NoSleep()


@pytest.fixture
async def client(fake: FakeSources, sleeps: NoSleep) -> AsyncIterator[PoliteClient]:
    c = PoliteClient("test", per_minute=60_000, transport=fake.transport(), sleep=sleeps)
    yield c
    await c.aclose()


@pytest.fixture
def gii_config() -> GiiConfig:
    return GiiConfig(base_url=GII, laws=(GiiLaw("kschg"),))


@pytest.fixture
def neuris_config() -> NeurisConfig:
    return NeurisConfig(base_url=NEURIS, queries=({"court": "BAG", "searchTerm": "Kündigung"},))


@pytest.fixture
def oldp_config() -> OldpConfig:
    return OldpConfig(
        base_url=OLDP,
        skip_source_hosts=("rechtsinformationen.bund.de",),
        attribution="Quelle: Open Legal Data (de.openlegaldata.io), ODbL v1.0.",
    )


@pytest.fixture
def index() -> MemoryIndex:
    return MemoryIndex(DIM)


@pytest.fixture
def state() -> MemoryStateStore:
    return MemoryStateStore()


@pytest.fixture
def embedder(llm: LLMClient, receipts: ReceiptKey) -> LegalEmbedder:
    return LegalEmbedder(llm, receipts)


@pytest.fixture
def ingestor(index: MemoryIndex, embedder: LegalEmbedder, state: MemoryStateStore) -> Ingestor:
    return Ingestor(index, embedder, state)


@pytest.fixture
def pg_url() -> Iterator[str]:
    url = os.environ.get("CASEPAL_TEST_PG_URL")
    if not url:
        pytest.skip("CASEPAL_TEST_PG_URL not set (Postgres + pgvector contract tests)")
    return url


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Live source checks only run when selected explicitly (pytest -m live, nightly)."""
    if "live" in (config.option.markexpr or ""):
        return
    skip = pytest.mark.skip(reason="live source check: run with -m live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
