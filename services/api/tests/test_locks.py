"""Per-case turn locks: one turn at a time per case, also across api instances (Postgres)."""

from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import create_engine

from casepal_api.agent.locks import CaseLocks, InProcessCaseLocks, PostgresCaseLocks, lock_key


async def _overlap(first: CaseLocks, second: CaseLocks, a: str, b: str) -> list[str]:
    log: list[str] = []

    async def turn(locks: CaseLocks, case_id: str, name: str) -> None:
        async with locks.hold(case_id):
            log.append(f"{name}:start")
            await asyncio.sleep(0.2)
            log.append(f"{name}:end")

    await asyncio.gather(turn(first, a, "one"), turn(second, b, "two"))
    return log


async def test_in_process_serialises_same_case_only() -> None:
    locks = InProcessCaseLocks()
    same = await _overlap(locks, locks, "case-1", "case-1")
    assert same in (
        ["one:start", "one:end", "two:start", "two:end"],
        ["two:start", "two:end", "one:start", "one:end"],
    )
    other = await _overlap(locks, locks, "case-1", "case-2")
    assert other[:2] == ["one:start", "two:start"]  # different cases run in parallel


def test_lock_key_is_stable_and_signed_64bit() -> None:
    assert lock_key("case-1") == lock_key("case-1")
    assert lock_key("case-1") != lock_key("case-2")
    assert -(2**63) <= lock_key("case-1") < 2**63


@pytest.mark.pg
@pytest.mark.skipif(not os.environ.get("CASEPAL_TEST_PG_URL"), reason="CASEPAL_TEST_PG_URL not set")
async def test_postgres_locks_serialise_across_instances() -> None:
    url = os.environ["CASEPAL_TEST_PG_URL"]
    # two "instances": separate engines, separate in-process lock tables
    first = PostgresCaseLocks(create_engine(url))
    second = PostgresCaseLocks(create_engine(url))
    log = await _overlap(first, second, "case-pg-1", "case-pg-1")
    assert log in (
        ["one:start", "one:end", "two:start", "two:end"],
        ["two:start", "two:end", "one:start", "one:end"],
    )
    parallel = await _overlap(first, second, "case-pg-1", "case-pg-2")
    assert parallel[:2] in (["one:start", "two:start"], ["two:start", "one:start"])
