"""Documents (brief §2): upload → encrypted original → background processing → pseudonymised
pages + redacted copy. The model only ever gets the pseudonymised page text."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.db import Case, Document, DocumentPage, DocumentRequest, SqlReviewQueue
from casepal_api.templates import TemplateRegistry
from casepal_core.logging import get_logger
from casepal_core.pii import Finding
from casepal_docs import crypto
from casepal_docs.blobstore import BlobStore
from casepal_docs.formats import MAX_BYTES, sniff
from casepal_docs.processor import DocumentProcessor
from casepal_vault.policy import Principal, PrincipalKind

_log = get_logger("documents")

PIPELINE = Principal(PrincipalKind.DOCUMENT_PIPELINE, "document-pipeline")


class DocumentVault(Protocol):
    def wrap_document_key(self, case_id: str, document_id: str, key: bytes) -> bytes: ...

    def unwrap_document_key(
        self, case_id: str, document_id: str, wrapped: bytes, principal: Principal
    ) -> bytes: ...


class UploadError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _blob_name(case_id: str, document_id: str) -> str:
    return f"{case_id}/{document_id}"


class DocumentService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        blobs: BlobStore,
        vault: DocumentVault,
        processor: DocumentProcessor,
        templates: TemplateRegistry | None = None,
    ) -> None:
        self._sessions = sessions
        self._blobs = blobs
        self._vault = vault
        self._processor = processor
        self._templates = templates or TemplateRegistry()
        self._review = SqlReviewQueue(sessions)

    # ---- upload (client) ----------------------------------------------------------------

    def upload(self, case_id: str, data: bytes, checklist_key: str | None) -> str:
        if not data:
            raise UploadError("empty")
        if len(data) > MAX_BYTES:
            raise UploadError("too_large")
        kind = sniff(data)
        if kind is None:
            raise UploadError("unsupported_type")
        document_id = str(uuid.uuid4())
        key = crypto.new_document_key()
        wrapped = self._vault.wrap_document_key(case_id, document_id, key)
        self._blobs.put(
            "originals",
            _blob_name(case_id, document_id),
            crypto.encrypt(key, data, f"{case_id}|{document_id}"),
        )
        with self._sessions.begin() as s:
            s.add(
                Document(
                    id=document_id,
                    case_id=case_id,
                    checklist_key=checklist_key,
                    kind=kind.value,
                    size_bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    wrapped_key=wrapped,
                )
            )
        _log.info("document.uploaded", case_id=case_id, document_id=document_id, count=len(data))
        return document_id

    # ---- processing (job) ---------------------------------------------------------------

    async def process(self, document_id: str) -> str:
        with self._sessions.begin() as s:
            doc = s.get(Document, document_id)
            if doc is None or doc.status not in ("uploaded", "processing"):
                return doc.status if doc else "missing"
            doc.status = "processing"
            case_id, wrapped = doc.case_id, doc.wrapped_key
        key = await asyncio.to_thread(
            self._vault.unwrap_document_key, case_id, document_id, wrapped, PIPELINE
        )
        blob = await asyncio.to_thread(
            self._blobs.get, "originals", _blob_name(case_id, document_id)
        )
        data = crypto.decrypt(key, blob, f"{case_id}|{document_id}")
        try:
            result = await self._processor.process(case_id, data)
        except Exception as exc:  # never let a broken file through
            _log.error(
                "document.processing_failed", case_id=case_id, document_id=document_id, exc_info=exc
            )
            result = None
        del data, key

        now = datetime.now(UTC)
        status = result.status if result else "blocked_review"
        reason = (result.reason if result else "pipeline_error") or None
        if result is not None and result.status == "ready" and result.redacted_pdf is not None:
            await asyncio.to_thread(
                self._blobs.put,
                "redacted",
                _blob_name(case_id, document_id) + ".pdf",
                result.redacted_pdf,
            )
        if status == "infected":
            # Never keep malware, not even encrypted.
            await asyncio.to_thread(
                self._blobs.delete, "originals", _blob_name(case_id, document_id)
            )
        with self._sessions.begin() as s:
            doc = s.get(Document, document_id)
            assert doc is not None  # noqa: S101
            doc.status, doc.reason, doc.processed_at = status, reason, now
            if result is not None and status == "ready":
                doc.page_count = len(result.pages)
                for page in result.pages:
                    s.add(
                        DocumentPage(
                            document_id=document_id,
                            page_no=page.number,
                            source=page.source,
                            text=page.content.text if page.content else None,
                            receipt=page.content.receipt if page.content else None,
                        )
                    )
                self._name(s, doc, [p.content.text for p in result.pages if p.content])
                if doc.checklist_key:
                    for req in s.scalars(
                        select(DocumentRequest).where(
                            DocumentRequest.case_id == case_id,
                            DocumentRequest.checklist_key == doc.checklist_key,
                        )
                    ):
                        req.status = "uploaded"
        if status == "blocked_review":
            findings: Sequence[Finding] = (
                result.fail_closed.findings if result and result.fail_closed else ()
            )
            await asyncio.to_thread(
                self._review.enqueue,
                case_id,
                "document",
                document_id,
                reason or "blocked",
                None,
                findings,
            )
        _log.info(
            "document.processed",
            case_id=case_id,
            document_id=document_id,
            status=status,
            reason=reason or "none",
        )
        return status

    def _name(self, s: Session, doc: Document, texts: Sequence[str]) -> None:
        """Generic name from the first page with text (pseudonymised; the template's rules,
        never the file name). A document dropped without an item is filed under its type's."""
        case = s.get(Case, doc.case_id)
        template = self._templates.get(case.template_id) if case else None
        first = next((t for t in texts if t.strip()), "")
        found = template.classify(first) if template else None
        if found is None:
            return
        doc.doc_type = found.key
        if doc.checklist_key is None:
            doc.checklist_key = found.checklist

    # ---- access -------------------------------------------------------------------------

    def for_case(self, case_id: str) -> list[Document]:
        with self._sessions() as s:
            return list(
                s.scalars(
                    select(Document)
                    .where(Document.case_id == case_id)
                    .order_by(Document.created_at)
                )
            )

    def pages(self, case_id: str, document_id: str) -> list[DocumentPage]:
        with self._sessions() as s:
            doc = s.get(Document, document_id)
            if doc is None or doc.case_id != case_id:
                return []
            return list(
                s.scalars(
                    select(DocumentPage)
                    .where(DocumentPage.document_id == document_id)
                    .order_by(DocumentPage.page_no)
                )
            )

    def redacted(self, case_id: str, document_id: str) -> bytes | None:
        with self._sessions() as s:
            doc = s.get(Document, document_id)
        if doc is None or doc.case_id != case_id or doc.status != "ready":
            return None
        return self._blobs.get("redacted", _blob_name(case_id, document_id) + ".pdf")

    def original(
        self, case_id: str, document_id: str, principal: Principal
    ) -> tuple[bytes, str] | None:
        """Handling lawyer only — enforced and audited by the vault when unwrapping the key."""
        with self._sessions() as s:
            doc = s.get(Document, document_id)
        if doc is None or doc.case_id != case_id or doc.status == "infected":
            return None
        key = self._vault.unwrap_document_key(case_id, document_id, doc.wrapped_key, principal)
        blob = self._blobs.get("originals", _blob_name(case_id, document_id))
        return crypto.decrypt(key, blob, f"{case_id}|{document_id}"), doc.kind

    def mark_checked(self, document_id: str) -> None:
        with self._sessions.begin() as s:
            doc = s.get(Document, document_id)
            if doc is not None:
                doc.checked = True


class JobRunner(Protocol):
    async def enqueue(self, document_id: str) -> None: ...


class ImmediateRunner:
    """Tests: process before the upload request returns."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service

    async def enqueue(self, document_id: str) -> None:
        await self._service.process(document_id)


class InProcessRunner:
    """Local development: process in the background of the API process (lost on restart)."""

    def __init__(self, service: DocumentService) -> None:
        self._service = service
        self._tasks: set[asyncio.Task[str]] = set()

    async def enqueue(self, document_id: str) -> None:
        task = asyncio.create_task(self._service.process(document_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
