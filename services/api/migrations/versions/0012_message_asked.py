"""app: message.asked, the points the code's plan had an agent answer ask about

"Unbekannt" from the client's next message is taken only for these points (ADR-0027). Fact keys
only, never case text. Existing messages keep NULL: no "unbekannt" is taken for them.

Revision ID: 0012
Revises: 0011
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("message") as batch:
        batch.add_column(sa.Column("asked", sa.String(512), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("message") as batch:
        batch.drop_column("asked")
