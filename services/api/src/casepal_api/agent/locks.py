"""Per-case serialisation of agent turns (ADR-0023).

One turn at a time per case: two browser tabs or a retry must not interleave model rounds and tool
calls. In-process locks suffice for one instance; with several api replicas (Azure Container
Apps) a Postgres session-level advisory lock serialises across instances.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol

from sqlalchemy import Engine, text


class CaseLocks(Protocol):
    def hold(self, case_id: str) -> AbstractAsyncContextManager[None]: ...


class InProcessCaseLocks:
    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def hold(self, case_id: str) -> AsyncIterator[None]:
        lock = self._locks.setdefault(case_id, asyncio.Lock())
        async with lock:
            yield


def lock_key(case_id: str) -> int:
    """Stable signed 64-bit key for pg_advisory_lock (namespace + case id)."""
    digest = hashlib.sha256(f"casepal-turn|{case_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


class PostgresCaseLocks:
    """Session-level advisory lock on a dedicated connection for the duration of the turn."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._local = InProcessCaseLocks()  # avoids holding many connections for one instance

    @asynccontextmanager
    async def hold(self, case_id: str) -> AsyncIterator[None]:
        key = lock_key(case_id)
        async with self._local.hold(case_id):
            conn = await asyncio.to_thread(self._engine.connect)
            try:
                await asyncio.to_thread(
                    lambda: conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": key})
                )
                try:
                    yield
                finally:
                    await asyncio.to_thread(
                        lambda: conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
                    )
            finally:
                await asyncio.to_thread(conn.close)
