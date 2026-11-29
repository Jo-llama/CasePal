"""legal: chunk index (full text + pgvector) and ingestion state

Public legal sources only. Postgres only: other dialects (sqlite in tests) skip this revision.
The vector dimension is fixed at creation from $CASEPAL_EMBEDDING_DIM (default 1536); changing
the embedding model means a new migration that rebuilds the column and re-ingests.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

import os

from alembic import op
from sqlalchemy import text

from casepal_legal.index.pg import SCHEMA_V1_DROP, schema_v1_statements

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if not _postgres():
        return
    for statement in schema_v1_statements(int(os.environ.get("CASEPAL_EMBEDDING_DIM", "1536"))):
        op.execute(text(statement))


def downgrade() -> None:
    if not _postgres():
        return
    for statement in SCHEMA_V1_DROP:
        op.execute(text(statement))
