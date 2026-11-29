"""app: staff users, cases, assignments, pseudonyms, invitations, OTP, sessions

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "staff_user",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("entra_oid", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_table(
        "case",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("reference", sa.String(32), nullable=False),
        sa.Column("template_id", sa.String(64), nullable=False),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("locale", sa.String(5), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("staff_user.id"), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("closed_at", TS, nullable=True),
        sa.Column("purge_after", TS, nullable=True),
    )
    op.create_table(
        "case_assignment",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "case_id", sa.String(36), sa.ForeignKey("case.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("staff_user_id", sa.String(36), sa.ForeignKey("staff_user.id"), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("valid_from", TS, nullable=False),
        sa.Column("valid_to", TS, nullable=True),
    )
    op.create_index("ix_case_assignment_case_id", "case_assignment", ["case_id"])
    op.create_table(
        "pseudonym",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "case_id", sa.String(36), sa.ForeignKey("case.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("token", sa.String(48), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("role_label", sa.String(32), nullable=True),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("case_id", "token", name="uq_pseudonym_case_token"),
    )
    op.create_index("ix_pseudonym_case_id", "pseudonym", ["case_id"])
    op.create_table(
        "client_invitation",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "case_id", sa.String(36), sa.ForeignKey("case.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("recipient_token", sa.String(48), nullable=False),
        sa.Column("otp_channel", sa.String(8), nullable=False),
        sa.Column("otp_destination_token", sa.String(48), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("staff_user.id"), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("revoked_at", TS, nullable=True),
        sa.Column("revoked_by", sa.String(36), nullable=True),
        sa.Column("submitted_at", TS, nullable=True),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("locked_until", TS, nullable=True),
        sa.Column("otp_window_start", TS, nullable=True),
        sa.Column("otp_sends_in_window", sa.Integer(), nullable=False),
    )
    op.create_index("ix_client_invitation_case_id", "client_invitation", ["case_id"])
    op.create_table(
        "otp_challenge",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "invitation_id",
            sa.String(36),
            sa.ForeignKey("client_invitation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("consumed_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_otp_challenge_invitation_id", "otp_challenge", ["invitation_id"])
    op.create_table(
        "client_session",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("session_hash", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "invitation_id",
            sa.String(36),
            sa.ForeignKey("client_invitation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_id", sa.String(36), nullable=False),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("last_seen_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("ended_at", TS, nullable=True),
    )
    op.create_index("ix_client_session_invitation_id", "client_session", ["invitation_id"])
    op.create_index("ix_client_session_case_id", "client_session", ["case_id"])


def downgrade() -> None:
    for table in (
        "client_session",
        "otp_challenge",
        "client_invitation",
        "pseudonym",
        "case_assignment",
        "case",
        "staff_user",
    ):
        op.drop_table(table)
