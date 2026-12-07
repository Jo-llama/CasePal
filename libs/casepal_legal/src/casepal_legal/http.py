"""Polite HTTP for public sources: rate limit, retries with backoff, conditional-GET cache.

* A token bucket limits requests per source (NeuRIS: 600/min per IP documented; Open Legal Data:
  5,000/h with a token). We stay well below.
* 429, 502, 503, 504 and transport errors are retried with exponential backoff and jitter;
  ``Retry-After`` (seconds or HTTP date) is honoured.
* Responses are cached on disk with ETag / Last-Modified. A cached entry younger than
  ``max_age`` is served without a request; older entries are revalidated (304 → cached body).
  The cache is an optimisation: a cache that cannot be read or written is logged and skipped, and
  the request goes to the source.
"""

from __future__ import annotations

import asyncio
import email.utils
import hashlib
import json
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from casepal_core.logging import get_logger

_log = get_logger("legal.http")

USER_AGENT = "casepal-legal-ingest/0.1 (+public legal sources; contact via operator)"
RETRY_STATUS = frozenset({429, 502, 503, 504})


class SourceUnavailable(Exception):
    """The source kept failing after all retries (the ingestion run stops, watermark unchanged)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RateLimiter:
    """Token bucket: at most ``per_minute`` requests per minute, bursts up to ``burst``."""

    def __init__(
        self,
        per_minute: float,
        burst: int = 5,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute must be positive")
        self._rate = per_minute / 60.0
        self._burst = float(burst)
        self._tokens = float(burst)
        self._clock = clock
        self._sleep = sleep
        self._last = clock()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
                self._last = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                await self._sleep((1 - self._tokens) / self._rate)


@dataclass(frozen=True, slots=True)
class CachedResponse:
    status_code: int
    content: bytes
    from_cache: bool

    def json(self) -> object:
        return json.loads(self.content)

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")


class DiskCache:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _paths(self, url: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(url.encode()).hexdigest()
        base = self._root / digest[:2] / digest
        return base.with_suffix(".body"), base.with_suffix(".meta")

    def load(self, url: str) -> tuple[bytes, dict[str, object]] | None:
        body, meta = self._paths(url)
        try:
            if not (body.is_file() and meta.is_file()):
                return None
            data = json.loads(meta.read_text())
            return body.read_bytes(), data if isinstance(data, dict) else {}
        except (OSError, ValueError) as exc:
            _log.warning("legal.http.cache_unreadable", error_type=type(exc).__name__.lower())
            return None

    def store(self, url: str, content: bytes, headers: Mapping[str, str], now: float) -> None:
        body, meta = self._paths(url)
        record = {
            "etag": headers.get("etag"),
            "last_modified": headers.get("last-modified"),
            "fetched_at": now,
        }
        try:
            body.parent.mkdir(parents=True, exist_ok=True)
            body.write_bytes(content)
            meta.write_text(json.dumps(record))
        except OSError as exc:
            _log.warning("legal.http.cache_unwritable", error_type=type(exc).__name__.lower())

    def touch(self, url: str, now: float) -> None:
        loaded = self.load(url)
        if loaded is not None:
            _, meta = self._paths(url)
            data = dict(loaded[1])
            data["fetched_at"] = now
            try:
                meta.write_text(json.dumps(data))
            except OSError as exc:
                _log.warning("legal.http.cache_unwritable", error_type=type(exc).__name__.lower())


def retry_after_seconds(value: str | None, now: float) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, parsed.timestamp() - now)


class PoliteClient:
    def __init__(
        self,
        source: str,
        *,
        per_minute: float,
        cache: DiskCache | None = None,
        headers: Mapping[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        max_attempts: int = 6,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        timeout: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.source = source
        self._limiter = RateLimiter(per_minute, sleep=sleep)
        self._cache = cache
        self._max_attempts = max_attempts
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._sleep = sleep
        self._now = wall_clock
        self.requests = 0  # network requests actually sent (tests and run stats)
        self._client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            transport=transport,
            timeout=timeout,
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _backoff(self, attempt: int) -> float:
        delay = min(self._max_delay, self._base_delay * float(2 ** (attempt - 1)))
        return delay * (0.5 + random.random() / 2)  # noqa: S311 - jitter, not crypto

    async def get(
        self, url: str, *, params: Mapping[str, str | int] | None = None, max_age: float = 0
    ) -> CachedResponse:
        full = str(httpx.URL(url, params=params)) if params else url
        cached = self._cache.load(full) if self._cache else None
        now = self._now()
        if cached is not None and max_age > 0:
            fetched = cached[1].get("fetched_at")
            if isinstance(fetched, int | float) and now - fetched < max_age:
                return CachedResponse(200, cached[0], from_cache=True)
        conditional: dict[str, str] = {}
        if cached is not None:
            meta = cached[1]
            if isinstance(meta.get("etag"), str):
                conditional["If-None-Match"] = str(meta["etag"])
            if isinstance(meta.get("last_modified"), str):
                conditional["If-Modified-Since"] = str(meta["last_modified"])

        for attempt in range(1, self._max_attempts + 1):
            await self._limiter.acquire()
            self.requests += 1
            try:
                response = await self._client.get(full, headers=conditional)
            except httpx.TransportError as exc:
                _log.warning(
                    "legal.http.transport_error",
                    source=self.source,
                    attempt=attempt,
                    error_type=type(exc).__name__.lower(),
                )
                if attempt == self._max_attempts:
                    raise SourceUnavailable("transport_error") from None
                await self._sleep(self._backoff(attempt))
                continue
            if response.status_code == 304 and cached is not None:
                if self._cache:
                    self._cache.touch(full, self._now())
                return CachedResponse(200, cached[0], from_cache=True)
            if response.status_code in RETRY_STATUS:
                _log.warning(
                    "legal.http.retry",
                    source=self.source,
                    attempt=attempt,
                    status_code=response.status_code,
                )
                if attempt == self._max_attempts:
                    raise SourceUnavailable(f"http_{response.status_code}")
                wait = retry_after_seconds(response.headers.get("retry-after"), self._now())
                await self._sleep(
                    min(self._max_delay, wait) if wait is not None else self._backoff(attempt)
                )
                continue
            if response.status_code == 404:
                return CachedResponse(404, b"", from_cache=False)
            if response.status_code >= 400:
                raise SourceUnavailable(f"http_{response.status_code}")
            if self._cache:
                self._cache.store(full, response.content, response.headers, self._now())
            return CachedResponse(response.status_code, response.content, from_cache=False)
        raise SourceUnavailable("exhausted")  # pragma: no cover - loop always returns or raises
