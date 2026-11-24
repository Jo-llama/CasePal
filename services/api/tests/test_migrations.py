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


# Longest value the code writes into each length-limited column. SQLite does not enforce
# String(n), Postgres does: this test catches what the unit tests cannot (M4 bug, fixed in 0007).
WRITTEN_VALUES = {
    ("fact", "source_kind"): ["message", "document", "client_correction"],
    ("fact", "certainty"): ["sicher", "vermutet", "unbekannt"],
    ("fact", "value_provenance"): ["pseudonymised", "model_output"],
    ("fact", "status"): ["proposed", "confirmed", "corrected"],
    ("message", "status"): ["accepted", "blocked_review"],
    ("message", "provenance"): ["pseudonymised", "model_output"],
    ("document", "status"): [
        "uploaded",
        "processing",
        "ready",
        "infected",
        "rejected",
        "blocked_review",
    ],
    ("report", "status"): ["queued", "running", "ready", "failed"],
    ("report", "trigger"): ["confirmation", "staff"],
    ("case", "status"): [
        "draft",
        "invited",
        "intake",
        "submitted",
        "analysing",
        "report_ready",
        "closed",
        "purged",
    ],
    ("case_alert", "kind"): ["deadline_urgent", "deadline_expired"],
    ("case_assignment", "role"): ["handling_lawyer", "assistant"],
}


def test_string_columns_fit_the_values_the_code_writes() -> None:
    tables = {t.name: t for t in Base.metadata.sorted_tables}
    too_long = [
        f"{table}.{column}: {value!r}"
        for (table, column), values in WRITTEN_VALUES.items()
        for value in values
        if (length := tables[table].c[column].type.length) is not None and len(value) > length  # type: ignore[attr-defined]
    ]
    assert too_long == []
