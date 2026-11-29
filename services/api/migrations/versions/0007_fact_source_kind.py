"""app: fact.source_kind String(16) → String(32) ("client_correction" has 17 characters)

Postgres enforces the length (SQLite in unit tests does not), so client corrections on the
summary page failed with a 500 on Postgres since M4.

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("fact") as batch:
        batch.alter_column("source_kind", type_=sa.String(32), existing_nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("fact") as batch:
        batch.alter_column("source_kind", type_=sa.String(16), existing_nullable=False)
