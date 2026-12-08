"""App database: pseudonymised data only. Real values live in the vault (ADR-0004)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from casepal_core.audit import define_audit_table
from casepal_core.pii import Finding


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class StaffUser(Base):
    __tablename__ = "staff_user"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    entra_oid: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Case(Base):
    __tablename__ = "case"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    # The firm's own file number. Restricted to [A-Za-z0-9/._-] so it cannot hold a name.
    reference: Mapped[str] = mapped_column(String(32))
    template_id: Mapped[str] = mapped_column(String(64))
    template_version: Mapped[int] = mapped_column(Integer)
    locale: Mapped[str] = mapped_column(String(5), default="de")
    # draft → invited → intake → submitted → analysing → report_ready → closed → purged
    status: Mapped[str] = mapped_column(String(16), default="draft")
    created_by: Mapped[str] = mapped_column(ForeignKey("staff_user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Bundesland of the competent labour court (holidays for § 193 BGB); set by the lawyer.
    bundesland: Mapped[str | None] = mapped_column(String(2), nullable=True)


class CaseAssignment(Base):
    """Who works on a case. A handover closes one row (valid_to) and opens another."""

    __tablename__ = "case_assignment"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    staff_user_id: Mapped[str] = mapped_column(ForeignKey("staff_user.id"))
    role: Mapped[str] = mapped_column(String(16))  # handling_lawyer | assistant
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Pseudonym(Base):
    """Token, type and role of a participant or identifier. Never the real value."""

    __tablename__ = "pseudonym"
    __table_args__ = (UniqueConstraint("case_id", "token", name="uq_pseudonym_case_token"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    token: Mapped[str] = mapped_column(String(48))
    entity_type: Mapped[str] = mapped_column(String(32))
    role_label: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin: Mapped[str] = mapped_column(String(16))  # structured | detected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ClientInvitation(Base):
    __tablename__ = "client_invitation"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    recipient_token: Mapped[str] = mapped_column(String(48))  # e.g. [PERSON_1]
    otp_channel: Mapped[str] = mapped_column(String(8))  # sms | email
    otp_destination_token: Mapped[str] = mapped_column(String(48))  # [TELEFON_1] / [EMAIL_1]
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # sha256 of the link token
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(ForeignKey("staff_user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    otp_window_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    otp_sends_in_window: Mapped[int] = mapped_column(Integer, default=0)


class OtpChallenge(Base):
    __tablename__ = "otp_challenge"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    invitation_id: Mapped[str] = mapped_column(
        ForeignKey("client_invitation.id", ondelete="CASCADE"), index=True
    )
    code_hash: Mapped[str] = mapped_column(String(64))  # HMAC(otp_key, id|code)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ClientSession(Base):
    __tablename__ = "client_session"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_hash: Mapped[str] = mapped_column(String(64), unique=True)  # sha256 of the cookie
    invitation_id: Mapped[str] = mapped_column(
        ForeignKey("client_invitation.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Message(Base):
    """One chat message. ``text`` is pseudonymised (client) or model output (agent); ``receipt``
    lets the LLM wrapper re-verify it when it is sent again as history. The client's raw text
    lives only in the vault (raw_message, same id)."""

    __tablename__ = "message"
    __table_args__ = (UniqueConstraint("case_id", "seq", name="uq_message_case_seq"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    sender: Mapped[str] = mapped_column(String(8))  # client | agent
    status: Mapped[str] = mapped_column(String(16))  # accepted | blocked_review
    provenance: Mapped[str | None] = mapped_column(String(16), nullable=True)
    text: Mapped[str | None] = mapped_column(String, nullable=True)  # None while blocked
    receipt: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # agent: the fact keys the code's plan had this answer ask about (space-separated)
    asked: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Fact(Base):
    """A fact for the lawyer, with provenance (brief §3). ``value`` is model output (extracted by
    the agent) or pseudonymised text (corrected by the client); ``receipt`` as for messages."""

    __tablename__ = "fact"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(String)
    value_provenance: Mapped[str] = mapped_column(String(16))
    value_receipt: Mapped[str] = mapped_column(String(64))
    certainty: Mapped[str] = mapped_column(String(16))  # sicher | vermutet | unbekannt
    status: Mapped[str] = mapped_column(
        String(16), default="proposed"
    )  # proposed|corrected|confirmed
    source_kind: Mapped[str] = mapped_column(String(32))  # message | document | client_correction
    source_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    superseded_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DocumentRequest(Base):
    __tablename__ = "document_request"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    checklist_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | uploaded | declined
    requested_in_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Document(Base):
    """An uploaded document. The original is stored encrypted with a per-document key that the
    vault wrapped with the case key; only the handling lawyer (and the pipeline) can open it."""

    __tablename__ = "document"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    checklist_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # generic name from the pseudonymised text (template document_types), never the file name
    doc_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # uploaded → processing → ready | infected | rejected | blocked_review
    status: Mapped[str] = mapped_column(String(16), default="uploaded")
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    kind: Mapped[str] = mapped_column(String(8))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checked: Mapped[bool] = mapped_column(Boolean, default=False)  # agent cross-check done
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DocumentPage(Base):
    """Pseudonymised page text (+ receipt), the only form in which a document reaches the model."""

    __tablename__ = "document_page"
    __table_args__ = (UniqueConstraint("document_id", "page_no", name="uq_document_page"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), index=True
    )
    page_no: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16))  # text_layer | ocr
    text: Mapped[str | None] = mapped_column(String, nullable=True)
    receipt: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SummaryConfirmation(Base):
    __tablename__ = "summary_confirmation"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    invitation_id: Mapped[str] = mapped_column(String(36))
    fact_ids: Mapped[list[str]] = mapped_column(JSON)  # exactly what the client confirmed
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Report(Base):
    """Analysis report (ADR-0021). ``content`` is pseudonymised; real values are filled in only
    when the handling lawyer views or exports it."""

    __tablename__ = "report"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|ready|failed
    trigger: Mapped[str] = mapped_column(String(16))  # confirmation | staff
    requested_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)  # failure code
    content: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CaseAlert(Base):
    """Something the handling lawyer must see now, e.g. a short Klagefrist (ADR-0012)."""

    __tablename__ = "case_alert"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # deadline_urgent | deadline_expired
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ISO date
    source_fact_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CaseExport(Base):
    """A package released by the handling lawyer for the firm's DMS (ADR-0022). The package
    (real values) is encrypted in blob storage; its key is wrapped by the vault."""

    __tablename__ = "case_export"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(ForeignKey("case.id", ondelete="CASCADE"), index=True)
    report_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(
        String(16), default="ready"
    )  # ready|fetched|acknowledged|expired
    created_by: Mapped[str] = mapped_column(String(128))  # lawyer oid
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    wrapped_key: Mapped[bytes] = mapped_column(LargeBinary)


class ReviewItem(Base):
    __tablename__ = "review_item"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    case_id: Mapped[str] = mapped_column(String(64), index=True)
    item_type: Mapped[str] = mapped_column(String(16))  # message | document
    item_id: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(32))
    detector: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Entity types and offsets only — never text.
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SqlReviewQueue:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def enqueue(
        self,
        case_id: str,
        item_type: str,
        item_id: str,
        reason: str,
        detector: str | None,
        findings: Sequence[Finding],
    ) -> str:
        item = ReviewItem(
            case_id=case_id,
            item_type=item_type,
            item_id=item_id,
            reason=reason,
            detector=detector,
            findings=[
                {
                    "entity_type": f.entity_type,
                    "start": f.start,
                    "end": f.end,
                    "detector": f.detector,
                }
                for f in findings
            ],
        )
        with self._sessions.begin() as s:
            s.add(item)
        return item.id

    def open_items(self, case_id: str) -> list[ReviewItem]:
        with self._sessions() as s:
            return list(
                s.scalars(
                    select(ReviewItem)
                    .where(ReviewItem.case_id == case_id, ReviewItem.status == "open")
                    .order_by(ReviewItem.created_at)
                )
            )


audit_event = define_audit_table(Base.metadata)
