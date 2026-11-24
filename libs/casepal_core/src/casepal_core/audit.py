"""Append-only, hash-chained audit log (ADR-0013).

Both the app database and the vault database hold an ``audit_event`` table with this layout.
* Every row stores ``prev_hash`` and ``hash = sha256(prev_hash ‖ canonical row)``; ``verify``
  recomputes the chain and reports the first broken row.
* Rows hold IDs, codes and pseudonyms only — validated here, so a caller cannot write a name,
  an e-mail address or free text into the audit log.
* Postgres: a trigger refuses UPDATE, DELETE and TRUNCATE (migrations); appends are serialised
  with an advisory lock so the chain has no forks.
* An optional mirror receives every committed row (immutable blob storage in Azure, M9).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    func,
    insert,
    select,
    text,
)
from sqlalchemy.orm import Session, sessionmaker

from casepal_core.logging import get_logger

_log = get_logger("audit")

GENESIS = "0" * 64
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_CODE = re.compile(r"^[a-z0-9_.:-]{1,64}$")
_PSEUDONYM = re.compile(r"^\[[A-Z][A-Z_]{0,30}_\d{1,4}\]$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ADVISORY_KEY = 7_302_013  # any constant; one chain per database


class AuditRejected(ValueError):
    """The event contains a value that is not an ID, code or pseudonym."""


def _is_id(value: str) -> bool:
    """Lowercase codes (``document-pipeline``) or identifiers with a digit (UUIDs, ``lawyer-1``).
    A capitalised word without digits — a name — is not an ID."""
    return bool(
        _ID.fullmatch(value) and (_CODE.fullmatch(value) or any(c.isdigit() for c in value))
    )


def _valid_detail(key: str, value: Any) -> bool:
    if isinstance(value, bool | int):
        return True
    if isinstance(value, list | tuple):
        return len(value) <= 500 and all(_valid_detail(key, v) for v in value)
    if not isinstance(value, str):
        return False
    if key.endswith("tokens"):
        return bool(_PSEUDONYM.fullmatch(value))
    return bool(_is_id(value) or _PSEUDONYM.fullmatch(value) or _ISO_DATE.fullmatch(value))


@dataclass(frozen=True, slots=True)
class AuditEntry:
    action: str  # e.g. "reveal", "case.created", "report.viewed_real"
    outcome: str  # allowed | denied | done | failed
    actor_kind: str  # handling_lawyer | assistant | admin | client_session | service | integration
    actor_id: str
    case_id: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        for name, value in (
            ("action", self.action),
            ("outcome", self.outcome),
            ("actor_kind", self.actor_kind),
        ):
            if not _CODE.fullmatch(value):
                raise AuditRejected(name)
        if not _is_id(self.actor_id):
            raise AuditRejected("actor_id")
        for name, optional in (
            ("case_id", self.case_id),
            ("target_type", self.target_type),
            ("target_id", self.target_id),
        ):
            if optional is not None and not _is_id(optional):
                raise AuditRejected(name)
        for key, value in self.details.items():
            if not _CODE.fullmatch(key) or not _valid_detail(key, value):
                raise AuditRejected(f"details.{key}")


def define_audit_table(metadata: MetaData) -> Table:
    return Table(
        "audit_event",
        metadata,
        Column("seq", Integer, primary_key=True, autoincrement=True),
        Column("at", DateTime(timezone=True), nullable=False),
        Column("action", String(64), nullable=False),
        Column("outcome", String(16), nullable=False),
        Column("actor_kind", String(32), nullable=False),
        Column("actor_id", String(128), nullable=False),
        Column("case_id", String(64), nullable=True, index=True),
        Column("target_type", String(32), nullable=True),
        Column("target_id", String(128), nullable=True),
        Column("details", JSON, nullable=False),
        Column("prev_hash", String(64), nullable=False),
        Column("hash", String(64), nullable=False),
    )


POSTGRES_APPEND_ONLY = [
    """
    CREATE OR REPLACE FUNCTION casepal_audit_append_only() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'audit_event is append-only';
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    CREATE TRIGGER audit_event_no_update_delete BEFORE UPDATE OR DELETE ON audit_event
    FOR EACH ROW EXECUTE FUNCTION casepal_audit_append_only()
    """,
    """
    CREATE TRIGGER audit_event_no_truncate BEFORE TRUNCATE ON audit_event
    FOR EACH STATEMENT EXECUTE FUNCTION casepal_audit_append_only()
    """,
]
POSTGRES_APPEND_ONLY_DROP = [
    "DROP TRIGGER IF EXISTS audit_event_no_truncate ON audit_event",
    "DROP TRIGGER IF EXISTS audit_event_no_update_delete ON audit_event",
    "DROP FUNCTION IF EXISTS casepal_audit_append_only()",
]


def _canonical(row: Mapping[str, Any]) -> str:
    data = {k: row[k] for k in sorted(row) if k not in ("seq", "hash")}
    at = data["at"]
    if isinstance(at, datetime):
        data["at"] = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def row_hash(row: Mapping[str, Any]) -> str:
    return hashlib.sha256(f"{row['prev_hash']}|{_canonical(row)}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ChainCheck:
    ok: bool
    rows: int
    first_broken_seq: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "rows": self.rows, "first_broken_seq": self.first_broken_seq}


Mirror = Callable[[dict[str, Any]], None]


class SqlAuditLog:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        table: Table,
        *,
        mirror: Mirror | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessions = sessions
        self._table = table
        self._mirror = mirror
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()  # SQLite / single process; Postgres uses an advisory lock

    def append(self, entry: AuditEntry) -> dict[str, Any]:
        entry.validate()
        t = self._table
        with self._lock, self._sessions.begin() as s:
            if s.get_bind().dialect.name == "postgresql":
                s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_KEY})
            last = s.execute(select(t.c.hash).order_by(t.c.seq.desc()).limit(1)).scalar()
            row: dict[str, Any] = {
                "at": self._clock(),
                "action": entry.action,
                "outcome": entry.outcome,
                "actor_kind": entry.actor_kind,
                "actor_id": entry.actor_id,
                "case_id": entry.case_id,
                "target_type": entry.target_type,
                "target_id": entry.target_id,
                "details": {
                    k: list(v) if isinstance(v, tuple) else v for k, v in entry.details.items()
                },
                "prev_hash": last or GENESIS,
            }
            row["hash"] = row_hash(row)
            seq = s.execute(insert(t).values(**row).returning(t.c.seq)).scalar_one()
        stored = {**row, "seq": seq, "at": row["at"].isoformat()}
        if self._mirror is not None:
            try:
                self._mirror(stored)
            except Exception:  # the row is committed; the mirror is caught up by the export job
                _log.exception("audit.mirror_failed", count=seq)
        return stored

    def list(
        self,
        *,
        case_id: str | None = None,
        action: str | None = None,
        after_seq: int = 0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        t = self._table
        query = select(t).where(t.c.seq > after_seq).order_by(t.c.seq).limit(min(limit, 1000))
        if case_id is not None:
            query = query.where(t.c.case_id == case_id)
        if action is not None:
            query = query.where(t.c.action == action)
        with self._sessions() as s:
            rows = s.execute(query).mappings().all()
        return [_public(dict(r)) for r in rows]

    def verify(self) -> ChainCheck:
        t = self._table
        prev = GENESIS
        count = 0
        with self._sessions() as s:
            for r in s.execute(select(t).order_by(t.c.seq)).mappings():
                row = dict(r)
                count += 1
                if row["prev_hash"] != prev or row_hash(row) != row["hash"]:
                    return ChainCheck(False, count, int(row["seq"]))
                prev = row["hash"]
        return ChainCheck(True, count)

    def count(self) -> int:
        with self._sessions() as s:
            return int(s.execute(select(func.count()).select_from(self._table)).scalar() or 0)


def _public(row: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(row)
    at = out["at"]
    if isinstance(at, datetime):
        out["at"] = (at if at.tzinfo else at.replace(tzinfo=UTC)).isoformat()
    return out


def merge(*streams: Sequence[dict[str, Any]], source_names: Sequence[str]) -> list[dict[str, Any]]:
    """Merge audit rows of several services by time (for display)."""
    out = [
        {**row, "source": name}
        for name, rows in zip(source_names, streams, strict=True)
        for row in rows
    ]
    return sorted(out, key=lambda r: (r["at"], r["source"], r["seq"]))
