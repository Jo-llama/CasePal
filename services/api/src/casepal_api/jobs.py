"""Background jobs on Postgres (procrastinate, ADR-0008). Run the worker with:

procrastinate --app=casepal_api.jobs.app worker --queues=documents
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import TYPE_CHECKING

import procrastinate

if TYPE_CHECKING:
    from casepal_api.services import Services
    from casepal_api.settings import ApiSettings


def _conninfo() -> str:
    url = os.environ.get("CASEPAL_APP_DATABASE_URL", "")
    # SQLAlchemy URL → libpq URL
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


app = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=_conninfo()))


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


if __name__ == "__main__":  # python -m casepal_api.jobs ensure-schema
    import asyncio
    import sys

    if sys.argv[1:] == ["ensure-schema"]:
        asyncio.run(ensure_schema())
