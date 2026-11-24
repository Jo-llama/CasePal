"""App database (pseudonymised data only). M2: review queue. Cases, messages etc. follow in M3."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, String, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from casepal_core.pii import Finding


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class ReviewItem(Base):
    __tablename__ = "review_item"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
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
