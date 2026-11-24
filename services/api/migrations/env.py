"""Alembic environment. The database URL is read from $CASEPAL_APP_DATABASE_URL."""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine

from casepal_api.db import Base

target_metadata = Base.metadata


def run() -> None:
    url = context.config.attributes.get("url") or os.environ["CASEPAL_APP_DATABASE_URL"]
    connectable = create_engine(url)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


run()
