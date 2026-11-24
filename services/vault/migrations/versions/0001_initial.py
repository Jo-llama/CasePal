"""vault: case keys, entries, variants, raw messages

Revision ID: 0001
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "case_key",
        sa.Column("case_id", sa.String(64), primary_key=True),
        sa.Column("wrapped_dek", sa.LargeBinary(), nullable=False),
        sa.Column("kek_id", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "vault_entry",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("case_id", sa.String(64), nullable=False),
        sa.Column("token", sa.String(48), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("role_label", sa.String(32), nullable=True),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("full_index", sa.String(64), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("case_id", "token", name="uq_entry_case_token"),
        sa.UniqueConstraint("case_id", "entity_type", "full_index", name="uq_entry_case_value"),
    )
    op.create_index("ix_vault_entry_case_id", "vault_entry", ["case_id"])
    op.create_table(
        "vault_variant",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "entry_id",
            sa.Integer(),
            sa.ForeignKey("vault_entry.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_id", sa.String(64), nullable=False),
        sa.Column("blind_index", sa.String(64), nullable=False),
        sa.Column("compact", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_variant_case_index", "vault_variant", ["case_id", "blind_index"])
    op.create_table(
        "raw_message",
        sa.Column("message_id", sa.String(64), primary_key=True),
        sa.Column("case_id", sa.String(64), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_raw_message_case_id", "raw_message", ["case_id"])


def downgrade() -> None:
    op.drop_table("raw_message")
    op.drop_table("vault_variant")
    op.drop_table("vault_entry")
    op.drop_table("case_key")
