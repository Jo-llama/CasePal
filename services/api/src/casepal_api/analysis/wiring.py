"""Builds the analysis engine and its runners (shared by production wiring and tests)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from casepal_api.analysis.engine import AnalysisEngine, AnalysisVault
from casepal_api.analysis.prompts import register_catalogues
from casepal_api.templates import TemplateRegistry
from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_legal.catalogue import IssueCatalogue
from casepal_legal.index.base import SearchIndex
from casepal_legal.retrieve import Retriever
from casepal_llm import LLMClient


def _issues_dir() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "config" / "legal" / "issues"
        if candidate.is_dir():
            return candidate
    return Path("/app/config/legal/issues")


def load_catalogues(
    receipts: ReceiptKey, directory: Path | None = None
) -> dict[str, IssueCatalogue]:
    out: dict[str, IssueCatalogue] = {}
    for path in sorted((directory or _issues_dir()).glob("*.yaml")):
        catalogue = IssueCatalogue.load(path, receipts)
        out[catalogue.template] = catalogue
    return out


def wire_analysis(
    sessions: sessionmaker[Session],
    llm: LLMClient,
    prompts: PromptRegistry,
    templates: TemplateRegistry,
    receipts: ReceiptKey,
    index: SearchIndex,
    vault: AnalysisVault,
    *,
    model_name: str = "mock",
    clock: Callable[[], datetime] | None = None,
) -> AnalysisEngine:
    catalogues = load_catalogues(receipts)
    register_catalogues(prompts, catalogues.values())
    return AnalysisEngine(
        sessions,
        llm,
        prompts,
        templates,
        catalogues,
        Retriever(index, llm, receipts),
        vault,
        model_name=model_name,
        clock=clock,
    )


class AnalysisRunner(Protocol):
    async def enqueue(self, report_id: str) -> None: ...


class ImmediateAnalysis:
    """Tests: the report is ready before the request returns."""

    def __init__(self, engine: AnalysisEngine) -> None:
        self._engine = engine

    async def enqueue(self, report_id: str) -> None:
        await self._engine.run(report_id)


class InProcessAnalysis:
    """Local ad-hoc runs: in the API process (lost on restart)."""

    def __init__(self, engine: AnalysisEngine) -> None:
        self._engine = engine
        self._tasks: set[asyncio.Task[str]] = set()

    async def enqueue(self, report_id: str) -> None:
        task = asyncio.create_task(self._engine.run(report_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
