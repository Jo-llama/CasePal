"""app: chat messages, facts with provenance, document requests, summary confirmation

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def _case_fk() -> sa.Column[str]:
    return sa.Column(
        "case_id", sa.String(36), sa.ForeignKey("case.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "message",
        sa.Column("id", sa.String(36), primary_key=True),
        _case_fk(),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("sender", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("provenance", sa.String(16), nullable=True),
        sa.Column("text", sa.String(), nullable=True),
        sa.Column("receipt", sa.String(64), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("case_id", "seq", name="uq_message_case_seq"),
    )
    op.create_index("ix_message_case_id", "message", ["case_id"])
    op.create_table(
        "fact",
        sa.Column("id", sa.String(36), primary_key=True),
        _case_fk(),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("value_provenance", sa.String(16), nullable=False),
        sa.Column("value_receipt", sa.String(64), nullable=False),
        sa.Column("certainty", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source_kind", sa.String(16), nullable=False),
        sa.Column("source_message_id", sa.String(36), nullable=True),
        sa.Column("source_document_id", sa.String(36), nullable=True),
        sa.Column("source_page", sa.Integer(), nullable=True),
        sa.Column("superseded_by", sa.String(36), nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_fact_case_id", "fact", ["case_id"])
    op.create_table(
        "document_request",
        sa.Column("id", sa.String(36), primary_key=True),
        _case_fk(),
        sa.Column("checklist_key", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requested_in_message_id", sa.String(36), nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_document_request_case_id", "document_request", ["case_id"])
    op.create_table(
        "summary_confirmation",
        sa.Column("id", sa.String(36), primary_key=True),
        _case_fk(),
        sa.Column("invitation_id", sa.String(36), nullable=False),
        sa.Column("fact_ids", sa.JSON(), nullable=False),
        sa.Column("confirmed_at", TS, nullable=False),
    )
    op.create_index("ix_summary_confirmation_case_id", "summary_confirmation", ["case_id"])


def downgrade() -> None:
    for table in ("summary_confirmation", "document_request", "fact", "message"):
        op.drop_table(table)
