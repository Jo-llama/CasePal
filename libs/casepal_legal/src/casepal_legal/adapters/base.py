"""The adapter interface every legal source implements."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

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


@runtime_checkable
class Resumable(Protocol):
    """A source whose capped runs go on where they stopped instead of starting over.

    The ingestor stores ``resume_cursor`` after a run that stopped at the cap and hands it back
    through ``resume_from`` before the next one; the watermark advances only when a run of the
    series completes.
    """

    @property
    def resume_cursor(self) -> str | None: ...

    def resume_from(self, cursor: str | None) -> None: ...
