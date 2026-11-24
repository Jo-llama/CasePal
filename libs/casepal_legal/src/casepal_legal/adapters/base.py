"""The adapter interface every legal source implements."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from casepal_legal.model import LegalDocument, SourceId


class ParseError(Exception):
    """One source document could not be parsed; the run continues with the next one."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Adapter(Protocol):
    source: SourceId

    @property
    def available(self) -> bool:
        """False for stubs and unconfigured sources; the ingestor reports and skips them."""
        ...

    def documents(self, *, since: str | None, limit: int | None) -> AsyncIterator[LegalDocument]:
        """Yield documents changed since the watermark (sources without one yield all)."""
        ...

    @property
    def watermark(self) -> str | None:
        """Watermark to store after a complete run (None: keep the previous one)."""
        ...

    @property
    def failures(self) -> int:
        """Documents skipped because they could not be parsed."""
        ...
