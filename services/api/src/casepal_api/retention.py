"""Retention (brief §5, §8; ADR-0016): close → purge after the retention period.

Purging a case crypto-shreds it in the vault (case key and every real value), deletes its blobs
(originals, redacted copies, export packages) and every row of the case in the app database.
Only the audit logs remain — they hold IDs and pseudonyms only.

Cases that were never submitted (draft / invited / intake) are purged after ``stale_case_days``
without activity, so abandoned intakes do not keep personal data indefinitely.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.audit import AppAudit
from casepal_api.db import (
    Case,
    CaseAlert,
    CaseAssignment,
    CaseExport,
    ClientInvitation,
    ClientSession,
    Document,
    DocumentPage,
    DocumentRequest,
    Fact,
    Message,
    OtpChallenge,
    Pseudonym,
    Report,
    ReviewItem,
    SummaryConfirmation,
)
from casepal_core.logging import get_logger
from casepal_docs.blobstore import BlobNotFound, BlobStore

_log = get_logger("retention")

NOT_SUBMITTED = ("draft", "invited", "intake")
EXPORTS = "exports"


class ShreddingVault(Protocol):
    def shred_case(self, case_id: str, *, actor: str) -> None: ...


@dataclass
class PurgeStats:
    purged: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def export_blob_name(case_id: str, export_id: str) -> str:
    return f"{case_id}/{export_id}.zip.enc"


class RetentionService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        vault: ShreddingVault,
        blobs: BlobStore,
        audit: AppAudit,
        *,
        retention_days: int,
        stale_days: int,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = sessions
        self._vault = vault
        self._blobs = blobs
        self._audit = audit
        self._retention = timedelta(days=retention_days)
        self._stale = timedelta(days=stale_days)
        self._clock = clock or (lambda: datetime.now(UTC))

    # ---- lawyer actions --------------------------------------------------------------------

    def close(self, case_id: str, purge_in_days: int | None = None) -> datetime:
        now = self._clock()
        delay = self._retention if purge_in_days is None else timedelta(days=purge_in_days)
        with self._sessions.begin() as s:
            case = s.get(Case, case_id)
            if case is None:
                raise LookupError("case")
            case.status, case.closed_at, case.purge_after = "closed", now, now + delay
            return case.purge_after

    def reopen(self, case_id: str) -> None:
        with self._sessions.begin() as s:
            case = s.get(Case, case_id)
            if case is None or case.status != "closed":
                raise LookupError("case")
            has_report = s.scalar(
                select(func.count()).select_from(Report).where(Report.case_id == case_id)
            )
            case.status = "report_ready" if has_report else "submitted"
            case.closed_at = case.purge_after = None

    # ---- scheduled purge -------------------------------------------------------------------

    def due(self) -> list[str]:
        now = self._clock()
        with self._sessions() as s:
            closed = s.scalars(
                select(Case.id).where(Case.status == "closed", Case.purge_after <= now)
            ).all()
            stale = s.scalars(
                select(Case.id).where(
                    Case.status.in_(NOT_SUBMITTED), Case.created_at <= now - self._stale
                )
            ).all()
            fresh_activity = set(
                s.scalars(
                    select(Message.case_id).where(
                        Message.case_id.in_(stale), Message.created_at > now - self._stale
                    )
                ).all()
            )
        return list(closed) + [c for c in stale if c not in fresh_activity]

    def purge(self, case_id: str, *, reason: str) -> None:
        """Vault first: if shredding fails, nothing else is deleted and the next run retries."""
        self._vault.shred_case(case_id, actor="retention")
        with self._sessions() as s:
            documents = s.scalars(select(Document.id).where(Document.case_id == case_id)).all()
            exports = s.scalars(select(CaseExport.id).where(CaseExport.case_id == case_id)).all()
        names = [("originals", f"{case_id}/{d}") for d in documents]
        names += [("redacted", f"{case_id}/{d}.pdf") for d in documents]
        names += [(EXPORTS, export_blob_name(case_id, e)) for e in exports]
        for container, name in names:
            with contextlib.suppress(BlobNotFound):
                self._blobs.delete(container, name)
        self._delete_rows(case_id, documents)
        self._audit.record(
            "case.purged",
            "service",
            "retention",
            case_id=case_id,
            details={"reason": reason, "documents": len(documents)},
        )
        _log.info("case.purged", case_id=case_id, reason=reason, count=len(documents))

    def _delete_rows(self, case_id: str, documents: Sequence[str]) -> None:
        with self._sessions.begin() as s:
            invitations = s.scalars(
                select(ClientInvitation.id).where(ClientInvitation.case_id == case_id)
            ).all()
            if documents:
                s.execute(delete(DocumentPage).where(DocumentPage.document_id.in_(documents)))
            if invitations:
                s.execute(delete(OtpChallenge).where(OtpChallenge.invitation_id.in_(invitations)))
            for model in (
                ClientSession, Fact, Message, DocumentRequest, Document, SummaryConfirmation,
                Report, CaseAlert, CaseExport, ClientInvitation, Pseudonym, CaseAssignment,
            ):  # fmt: skip
                s.execute(delete(model).where(model.case_id == case_id))
            s.execute(delete(ReviewItem).where(ReviewItem.case_id == case_id))
            s.execute(delete(Case).where(Case.id == case_id))

    def run(self) -> PurgeStats:
        stats = PurgeStats()
        now = self._clock()
        with self._sessions() as s:
            closed = set(
                s.scalars(
                    select(Case.id).where(Case.status == "closed", Case.purge_after <= now)
                ).all()
            )
        for case_id in self.due():
            try:
                self.purge(case_id, reason="retention" if case_id in closed else "stale")
                stats.purged.append(case_id)
            except Exception:
                _log.exception("case.purge_failed", case_id=case_id)
                stats.failed.append(case_id)
        return stats
