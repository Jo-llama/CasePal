"""Background jobs on Postgres (procrastinate, ADR-0008). Run the worker with:

procrastinate --app=casepal_api.jobs.app worker --queues=documents,legal,analysis

Legal sources are ingested nightly (cron from $CASEPAL_LEGAL_INGEST_CRON, Europe/Berlin).
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import procrastinate

if TYPE_CHECKING:
    from casepal_api.services import Services
    from casepal_api.settings import ApiSettings


def _conninfo() -> str:
    url = os.environ.get("CASEPAL_APP_DATABASE_URL", "")
    # SQLAlchemy URL → libpq URL
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _connector() -> procrastinate.PsycopgConnector:
    """Azure: Postgres with Entra ID — every new pooled connection gets a fresh token of the
    managed identity as password (tokens expire after about an hour)."""
    if os.environ.get("CASEPAL_DATABASE_ENTRA_AUTH", "").lower() not in ("1", "true", "yes"):
        return procrastinate.PsycopgConnector(conninfo=_conninfo())
    import psycopg

    from casepal_core.service_auth import POSTGRES_SCOPE, ManagedIdentityToken

    token = ManagedIdentityToken(
        POSTGRES_SCOPE, os.environ.get("CASEPAL_MANAGED_IDENTITY_CLIENT_ID") or None
    )

    class EntraConnection(psycopg.AsyncConnection):
        @classmethod
        async def connect(cls, conninfo: str = "", **kwargs: Any):  # type: ignore[no-untyped-def]
            kwargs["password"] = token()
            return await super().connect(conninfo, **kwargs)

    return procrastinate.PsycopgConnector(
        conninfo=_conninfo(), connection_class=EntraConnection, max_lifetime=1800
    )


app = procrastinate.App(connector=_connector())


@lru_cache(maxsize=1)
def _services() -> Services:
    from casepal_api.services import build_services
    from casepal_api.settings import ApiSettings

    return build_services(ApiSettings())


@app.task(
    name="process_document", queue="documents", retry=procrastinate.RetryStrategy(max_attempts=3)
)
async def process_document(document_id: str) -> None:
    await _services().documents.process(document_id)


@app.task(name="run_analysis", queue="analysis", retry=procrastinate.RetryStrategy(max_attempts=2))
async def run_analysis(report_id: str) -> None:
    engine = _services().analysis
    if engine is not None:
        await engine.run(report_id)


RETENTION_CRON = os.environ.get("CASEPAL_RETENTION_CRON", "47 2 * * *")


@app.periodic(cron=RETENTION_CRON, periodic_id="retention_nightly", tzinfo="Europe/Berlin")
@app.task(name="purge_and_expire", queue="analysis", queueing_lock="purge_and_expire")
async def purge_and_expire(timestamp: int) -> None:
    """Retention (ADR-0016): purge due cases; delete expired export packages."""
    import asyncio

    svc = _services()
    if svc.retention is not None:
        await asyncio.to_thread(svc.retention.run)
    if svc.exports is not None:
        await asyncio.to_thread(svc.exports.expire)


LEGAL_CRON = os.environ.get("CASEPAL_LEGAL_INGEST_CRON", "17 3 * * *")


@app.periodic(cron=LEGAL_CRON, periodic_id="legal_nightly", tzinfo="Europe/Berlin")
@app.task(
    name="ingest_legal_sources",
    queue="legal",
    queueing_lock="ingest_legal_sources",  # never two runs at once
    retry=procrastinate.RetryStrategy(max_attempts=2, wait=600),
)
async def ingest_legal_sources(timestamp: int) -> None:
    from casepal_legal.factory import legal_runtime

    async with legal_runtime() as runtime:
        await runtime.ingest()


async def ensure_schema() -> None:
    """Create procrastinate's tables once (idempotent; safe if api and worker both call it)."""
    async with app.open_async():
        connector = app.connector
        exists = await connector.execute_query_one_async(
            "SELECT to_regclass('procrastinate_jobs') IS NOT NULL AS present"
        )
        if not exists["present"]:
            await app.schema_manager.apply_schema_async()


class ProcrastinateRunner:
    def __init__(self, settings: ApiSettings) -> None:
        self._settings = settings
        self._schema_checked = False

    async def enqueue(self, document_id: str) -> None:
        if not self._schema_checked:
            await ensure_schema()
            self._schema_checked = True
        async with app.open_async():
            await process_document.defer_async(document_id=document_id)


class ProcrastinateAnalysisRunner:
    def __init__(self, settings: ApiSettings) -> None:
        self._settings = settings
        self._schema_checked = False

    async def enqueue(self, report_id: str) -> None:
        if not self._schema_checked:
            await ensure_schema()
            self._schema_checked = True
        async with app.open_async():
            await run_analysis.defer_async(report_id=report_id)


if __name__ == "__main__":  # python -m casepal_api.jobs ensure-schema
    import asyncio
    import sys

    if sys.argv[1:] == ["ensure-schema"]:
        asyncio.run(ensure_schema())
