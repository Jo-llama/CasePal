"""Builds index, adapters, ingestor and retriever from settings."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from sqlalchemy import Engine

from casepal_core.sealed import ReceiptKey
from casepal_core.service_auth import database_engine
from casepal_legal.adapters.base import Adapter
from casepal_legal.adapters.eurlex import EurLexStubAdapter
from casepal_legal.adapters.gii import GiiAdapter
from casepal_legal.adapters.neuris import NeurisAdapter
from casepal_legal.adapters.oldp import OldpAdapter
from casepal_legal.config import SourcesConfig, load_sources
from casepal_legal.http import DiskCache, PoliteClient
from casepal_legal.index.base import SearchIndex
from casepal_legal.index.memory import MemoryIndex
from casepal_legal.index.pg import PgVectorIndex
from casepal_legal.ingest import (
    Ingestor,
    IngestStats,
    LegalEmbedder,
    MemoryStateStore,
    PgStateStore,
    StateStore,
)
from casepal_legal.model import SourceId
from casepal_legal.retrieve import Retriever
from casepal_legal.settings import IndexBackend, LegalSettings
from casepal_llm import LLMClient
from casepal_llm.factory import build_llm_client

_SEARCH_SCOPE = "https://search.azure.com/.default"


def _engine(settings: LegalSettings) -> Engine:
    engine: Engine = database_engine(
        settings.app_database_url,
        entra=settings.database_entra_auth,
        client_id=settings.managed_identity_client_id,
    )
    return engine


def build_index(settings: LegalSettings, engine: Engine | None = None) -> SearchIndex:
    if settings.legal_index is IndexBackend.MEMORY:
        return MemoryIndex(settings.embedding_dim)
    if settings.legal_index is IndexBackend.PGVECTOR:
        return PgVectorIndex(engine or _engine(settings), settings.embedding_dim)
    from casepal_legal.index.azure import AzureSearchIndex

    key = settings.azure_search_api_key
    if key is not None and key.get_secret_value():
        return AzureSearchIndex(
            settings.azure_search_endpoint,
            settings.azure_search_index,
            settings.embedding_dim,
            api_key=key.get_secret_value(),
        )
    from azure.identity.aio import DefaultAzureCredential

    credential = DefaultAzureCredential()

    async def token() -> str:
        return (await credential.get_token(_SEARCH_SCOPE)).token

    return AzureSearchIndex(
        settings.azure_search_endpoint,
        settings.azure_search_index,
        settings.embedding_dim,
        token_provider=token,
    )


def build_state(settings: LegalSettings, engine: Engine | None = None) -> StateStore:
    if settings.legal_index is IndexBackend.MEMORY:
        return MemoryStateStore()
    return PgStateStore(engine or _engine(settings))


@dataclass
class LegalRuntime:
    settings: LegalSettings
    sources: SourcesConfig
    index: SearchIndex
    ingestor: Ingestor
    retriever: Retriever
    adapters: dict[SourceId, Adapter]
    clients: list[PoliteClient] = field(default_factory=list)

    async def ingest(
        self, sources: Sequence[SourceId] | None = None, *, limit: int | None = None
    ) -> list[IngestStats]:
        await self.index.ensure()
        wanted = list(sources or self.adapters)
        return [await self.ingestor.run(self.adapters[s], limit=limit) for s in wanted]


def build_adapters(
    settings: LegalSettings, sources: SourcesConfig
) -> tuple[dict[SourceId, Adapter], list[PoliteClient]]:
    cache = DiskCache(settings.legal_cache_dir)
    gii_client = PoliteClient("gii", per_minute=sources.gii.requests_per_minute, cache=cache)
    neuris_client = PoliteClient(
        "neuris", per_minute=sources.neuris.requests_per_minute, cache=cache
    )
    token = settings.oldp_api_token.get_secret_value() if settings.oldp_api_token else ""
    oldp_client = PoliteClient(
        "oldp",
        per_minute=sources.oldp.requests_per_minute,
        cache=cache,
        headers={"Authorization": f"Token {token}"} if token else None,
    )
    neuris = NeurisAdapter(neuris_client, sources.neuris)
    adapters: dict[SourceId, Adapter] = {
        SourceId.GII: GiiAdapter(gii_client, sources.gii, eli=neuris),
        SourceId.NEURIS: neuris,
        SourceId.OLDP: OldpAdapter(oldp_client, sources.oldp),
        SourceId.EURLEX: EurLexStubAdapter(),
    }
    return adapters, [gii_client, neuris_client, oldp_client]


@asynccontextmanager
async def legal_runtime(
    settings: LegalSettings | None = None,
    *,
    llm: LLMClient | None = None,
    receipts: ReceiptKey | None = None,
) -> AsyncIterator[LegalRuntime]:
    settings = settings or LegalSettings()
    receipts = receipts or ReceiptKey(settings.receipt_key_bytes())
    llm = llm or build_llm_client(settings, receipts=receipts)
    engine = None if settings.legal_index is not IndexBackend.PGVECTOR else _engine(settings)
    index = build_index(settings, engine)
    sources = load_sources(settings.legal_sources_config)
    adapters, clients = build_adapters(settings, sources)
    runtime = LegalRuntime(
        settings=settings,
        sources=sources,
        index=index,
        ingestor=Ingestor(index, LegalEmbedder(llm, receipts), build_state(settings, engine)),
        retriever=Retriever(index, llm, receipts),
        adapters=adapters,
        clients=clients,
    )
    try:
        yield runtime
    finally:
        for client in clients:
            await client.aclose()
        close = getattr(index, "aclose", None)
        if close is not None:
            await close()
        if engine is not None:
            engine.dispose()
