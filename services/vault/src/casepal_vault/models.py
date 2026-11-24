"""Vault database schema (separate database, separate role — ADR-0004)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from casepal_core.audit import define_audit_table


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class CaseKey(Base):
    __tablename__ = "case_key"

    case_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    wrapped_dek: Mapped[bytes] = mapped_column(LargeBinary)
    kek_id: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class VaultEntry(Base):
    __tablename__ = "vault_entry"
    __table_args__ = (
        UniqueConstraint("case_id", "token", name="uq_entry_case_token"),
        UniqueConstraint("case_id", "entity_type", "full_index", name="uq_entry_case_value"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(String(64), index=True)
    token: Mapped[str] = mapped_column(String(48))
    entity_type: Mapped[str] = mapped_column(String(32))
    role_label: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin: Mapped[str] = mapped_column(String(16))  # structured | detected
    full_index: Mapped[str] = mapped_column(String(64))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class VaultVariant(Base):
    __tablename__ = "vault_variant"
    __table_args__ = (Index("ix_variant_case_index", "case_id", "blind_index"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("vault_entry.id", ondelete="CASCADE"))
    case_id: Mapped[str] = mapped_column(String(64))
    blind_index: Mapped[str] = mapped_column(String(64))
    compact: Mapped[bool] = mapped_column(Boolean)


class RawMessage(Base):
    __tablename__ = "raw_message"

    message_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64), index=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class RawDraft(Base):
    """The client's unsubmitted form answers (raw personal data), one per invitation."""

    __tablename__ = "raw_draft"

    invitation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64), index=True)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class CaseOwner(Base):
    """The handling lawyer a case is bound to (Entra oid). Reveals for staff require a verified
    token of exactly this lawyer (ADR-0022). Handover = re-binding by the current owner (later)."""

    __tablename__ = "case_owner"

    case_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    lawyer_oid: Mapped[str] = mapped_column(String(128))
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


audit_event = define_audit_table(Base.metadata)
