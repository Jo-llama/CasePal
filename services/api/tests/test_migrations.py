from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from casepal_api.db import Base

SERVICE = Path(__file__).resolve().parents[1]


def test_alembic_matches_models(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'app.db'}"
    config = Config(str(SERVICE / "alembic.ini"))
    config.attributes["url"] = url
    command.upgrade(config, "head")
    inspector = inspect(create_engine(url))
    migrated = {
        t: {c["name"] for c in inspector.get_columns(t)} for t in inspector.get_table_names()
    }
    migrated.pop("alembic_version")
    assert migrated == {t.name: {c.name for c in t.columns} for t in Base.metadata.sorted_tables}
    command.downgrade(config, "base")
