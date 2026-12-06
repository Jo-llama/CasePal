"""legal: resume cursor for ingestion runs that stop at the document cap

A backlog larger than a source's document cap used to start over every night and never clear;
the cursor lets the next run go on where the last one stopped. Postgres only, like 0005.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

from casepal_legal.index.pg import SCHEMA_V2_DROP, schema_v2_statements

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def _postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if not _postgres():
        return
    for statement in schema_v2_statements():
        op.execute(text(statement))


def downgrade() -> None:
    if not _postgres():
        return
    for statement in SCHEMA_V2_DROP:
        op.execute(text(statement))
