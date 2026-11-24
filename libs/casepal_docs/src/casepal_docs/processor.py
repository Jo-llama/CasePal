"""Document processing (brief §2): scan → extract → pseudonymise every page → redact.

Fail closed: an infected, unreadable or unscannable file, or any page that the pseudonymiser does
not accept, stops the document. Nothing of it is given to the model; it goes to review.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from casepal_core.pii import Accepted, FailClosed
from casepal_docs.extract import ExtractionError, OcrEngine, load_pages
from casepal_docs.formats import MAX_BYTES, sniff
from casepal_docs.redact import images_to_pdf, redact_page
from casepal_docs.scanner import MalwareScanner, ScanVerdict

Pseudonymise = Callable[[str, str], Awaitable[Accepted | FailClosed]]


@dataclass(frozen=True, slots=True)
class ProcessedPage:
    number: int
    source: str  # text_layer | ocr
    content: Accepted | None  # None for pages without any text


@dataclass
class ProcessResult:
    status: str  # ready | infected | rejected | blocked_review
    reason: str = ""
    pages: list[ProcessedPage] = field(default_factory=list)
    redacted_pdf: bytes | None = None
    failed_page: int | None = None
    fail_closed: FailClosed | None = None


class DocumentProcessor:
    def __init__(
        self, scanner: MalwareScanner, ocr: OcrEngine | None, pseudonymise: Pseudonymise
    ) -> None:
        self._scanner = scanner
        self._ocr = ocr
        self._pseudonymise = pseudonymise

    async def process(self, case_id: str, data: bytes) -> ProcessResult:
        if len(data) > MAX_BYTES:
            return ProcessResult("rejected", "too_large")
        kind = sniff(data)
        if kind is None:
            return ProcessResult("rejected", "unsupported_type")

        verdict = await asyncio.to_thread(self._scanner.scan, data)
        if verdict is ScanVerdict.INFECTED:
            return ProcessResult("infected", "malware")
        if verdict is not ScanVerdict.CLEAN:
            return ProcessResult("blocked_review", "scan_error")

        try:
            pages = await asyncio.to_thread(load_pages, data, kind, self._ocr)
        except ExtractionError as exc:
            status = (
                "rejected"
                if exc.reason in ("too_many_pages", "unreadable_pdf", "unreadable_image")
                else "blocked_review"
            )
            return ProcessResult(status, exc.reason)

        processed: list[ProcessedPage] = []
        images = []
        for page in pages:
            content: Accepted | None = None
            ranges: tuple[tuple[int, int], ...] = ()
            if page.text.strip():
                outcome = await self._pseudonymise(case_id, page.text)
                if isinstance(outcome, FailClosed):
                    return ProcessResult(
                        "blocked_review",
                        outcome.reason,
                        failed_page=page.number,
                        fail_closed=outcome,
                    )
                content, ranges = outcome, outcome.redactions
            images.append(await asyncio.to_thread(redact_page, page, ranges))
            processed.append(ProcessedPage(page.number, page.source, content))
        pdf = await asyncio.to_thread(images_to_pdf, images)
        return ProcessResult("ready", pages=processed, redacted_pdf=pdf)
