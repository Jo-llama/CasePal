from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from casepal_legal.http import (
    USER_AGENT,
    DiskCache,
    PoliteClient,
    RateLimiter,
    SourceUnavailable,
    retry_after_seconds,
)
from conftest import NoSleep

URL = "https://source.example/v1/items"


def _client(handler, sleeps: NoSleep, **kwargs) -> PoliteClient:
    return PoliteClient(
        "test",
        per_minute=60_000,
        transport=httpx.MockTransport(handler),
        sleep=sleeps,
        **kwargs,
    )


async def test_retries_overload_with_backoff(sleeps: NoSleep) -> None:
    answers = iter([503, 502, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(answers), json={"ok": True})

    client = _client(handler, sleeps)
    response = await client.get(URL)
    await client.aclose()
    assert response.json() == {"ok": True}
    assert client.requests == 3
    assert len(sleeps.calls) == 2
    assert 0.5 <= sleeps.calls[0] <= 1.0
    assert 1.0 <= sleeps.calls[1] <= 2.0


async def test_honours_retry_after(sleeps: NoSleep) -> None:
    answers = iter([httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)])
    client = _client(lambda r: next(answers), sleeps)
    await client.get(URL)
    await client.aclose()
    assert sleeps.calls == [7.0]


def test_retry_after_http_date() -> None:
    assert retry_after_seconds("Wed, 21 Oct 2015 07:28:10 GMT", 1445412480.0) == pytest.approx(10)
    assert retry_after_seconds("soon", 0) is None


async def test_gives_up_after_max_attempts(sleeps: NoSleep) -> None:
    client = _client(lambda r: httpx.Response(503), sleeps, max_attempts=3)
    with pytest.raises(SourceUnavailable) as raised:
        await client.get(URL)
    await client.aclose()
    assert raised.value.reason == "http_503"
    assert client.requests == 3


async def test_transport_errors_are_retried(sleeps: NoSleep) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200)

    client = _client(handler, sleeps)
    assert (await client.get(URL)).status_code == 200
    await client.aclose()


async def test_client_errors_are_not_retried(sleeps: NoSleep) -> None:
    client = _client(lambda r: httpx.Response(422), sleeps)
    with pytest.raises(SourceUnavailable):
        await client.get(URL)
    assert client.requests == 1
    assert (await _client(lambda r: httpx.Response(404), sleeps).get(URL)).status_code == 404
    await client.aclose()


async def test_conditional_get_uses_cache(tmp_path: Path, sleeps: NoSleep) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers.get("If-None-Match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=b"body-v1", headers={"ETag": '"v1"'})

    now = {"t": 1000.0}
    client = _client(handler, sleeps, cache=DiskCache(tmp_path), wall_clock=lambda: now["t"])
    first = await client.get(URL)
    second = await client.get(URL)
    assert first.content == second.content == b"body-v1"
    assert not first.from_cache
    assert second.from_cache
    assert seen[1].headers["If-None-Match"] == '"v1"'
    # fresh enough: no request at all
    now["t"] += 10
    third = await client.get(URL, max_age=60)
    assert third.from_cache
    assert len(seen) == 2
    await client.aclose()


async def test_user_agent_is_generic(sleeps: NoSleep) -> None:
    seen: list[httpx.Request] = []
    client = _client(lambda r: seen.append(r) or httpx.Response(200), sleeps)
    await client.get(URL)
    await client.aclose()
    assert seen[0].headers["User-Agent"] == USER_AGENT
    assert "@" not in USER_AGENT  # no personal contact data in requests to public sources


async def test_rate_limiter_spaces_requests() -> None:
    now = {"t": 0.0}
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        now["t"] += seconds

    limiter = RateLimiter(60, burst=1, clock=lambda: now["t"], sleep=sleep)
    for _ in range(3):
        await limiter.acquire()
    assert slept == [pytest.approx(1.0), pytest.approx(1.0)]  # 60/min → one per second


async def test_a_cache_that_cannot_be_written_does_not_fail_the_request(
    tmp_path: Path, sleeps: NoSleep
) -> None:
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("")  # the cache root cannot be created: like a read-only image directory
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=b"body", headers={"ETag": '"v1"'})

    client = _client(handler, sleeps, cache=DiskCache(blocked / "legal-cache"))
    first = await client.get(URL)
    second = await client.get(URL)
    assert first.content == second.content == b"body"
    assert len(calls) == 2  # nothing could be cached, so both went to the source
    await client.aclose()
