"""legal: validity range per chunk, so superseded statute versions can stay in the index

Existing rows get NULL in both columns: the one version we have covers every date (ADR-0024).
Postgres only, like 0005.

Revision ID: 0010
Revises: 0009
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

from casepal_legal.index.pg import SCHEMA_V3_DROP, schema_v3_statements

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if not _postgres():
        return
    for statement in schema_v3_statements():
        op.execute(text(statement))


def downgrade() -> None:
    if not _postgres():
        return
    for statement in SCHEMA_V3_DROP:
        op.execute(text(statement))
