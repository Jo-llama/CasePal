"""app: document.doc_type, the generic name of an uploaded document ("Abmahnung")

Found by code in the pseudonymised text (template document_types), never from the file name.
Existing documents keep NULL and are shown without a name, as before.

Revision ID: 0011
Revises: 0010
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("document") as batch:
        batch.add_column(sa.Column("doc_type", sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("document") as batch:
        batch.drop_column("doc_type")
