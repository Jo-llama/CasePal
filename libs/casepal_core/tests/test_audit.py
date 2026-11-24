from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import MetaData, create_engine, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_core.audit import AuditEntry, AuditRejected, SqlAuditLog, define_audit_table, merge


@pytest.fixture
def log_and_table() -> tuple[SqlAuditLog, Any, list[dict[str, Any]]]:
    metadata = MetaData()
    table = define_audit_table(metadata)
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    metadata.create_all(engine)
    mirrored: list[dict[str, Any]] = []
    audit = SqlAuditLog(sessionmaker(engine), table, mirror=mirrored.append)
    return audit, table, mirrored


def _entry(i: int = 0, **kw: Any) -> AuditEntry:
    base: dict[str, Any] = {
        "action": "reveal",
        "outcome": "allowed",
        "actor_kind": "handling_lawyer",
        "actor_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "case_id": f"case-{i}",
        "details": {"tokens": ["[PERSON_1]", "[ARBEITGEBER_1]"], "count": 2},
    }
    base.update(kw)
    return AuditEntry(**base)


def test_chain_and_mirror(log_and_table: tuple[SqlAuditLog, Any, list[dict[str, Any]]]) -> None:
    audit, _, mirrored = log_and_table
    first = audit.append(_entry(1))
    second = audit.append(_entry(2, action="report.viewed_real", target_type="report",
                                 target_id="r-1"))  # fmt: skip
    assert first["prev_hash"] == "0" * 64
    assert second["prev_hash"] == first["hash"]
    assert [m["seq"] for m in mirrored] == [1, 2]
    assert audit.verify().as_dict() == {"ok": True, "rows": 2, "first_broken_seq": None}
    assert [r["case_id"] for r in audit.list(case_id="case-2")] == ["case-2"]


def test_tampering_is_detected(
    log_and_table: tuple[SqlAuditLog, Any, list[dict[str, Any]]],
) -> None:
    audit, table, _ = log_and_table
    for i in range(4):
        audit.append(_entry(i))
    with audit._sessions.begin() as s:  # an attacker with write access to the table
        s.execute(update(table).where(table.c.seq == 3).values(outcome="denied"))
    check = audit.verify()
    assert not check.ok
    assert check.first_broken_seq == 3


@pytest.mark.parametrize(
    "entry",
    [
        _entry(actor_id="jolanthe@example.org"),
        _entry(case_id="Jolanthe Brückner"),
        _entry(details={"note": "Frau Brückner hat angerufen"}),
        _entry(details={"tokens": ["Jolanthe"]}),
        _entry(details={"document": "Jolanthe"}),
        _entry(target_id="Brueckner"),
        _entry(details={"tokens": ["case-1"]}),  # token lists hold pseudonyms only
        _entry(action="Reveal Names"),
        _entry(details={"Bad Key": 1}),
    ],
)
def test_only_ids_codes_and_pseudonyms(
    log_and_table: tuple[SqlAuditLog, Any, list[dict[str, Any]]], entry: AuditEntry
) -> None:
    audit, _, _ = log_and_table
    with pytest.raises(AuditRejected):
        audit.append(entry)
    assert audit.count() == 0


def test_merge_orders_by_time() -> None:
    a = [{"seq": 1, "at": "2026-11-24T10:00:00+00:00", "action": "x"}]
    b = [{"seq": 1, "at": "2026-11-24T09:00:00+00:00", "action": "y"}]
    merged = merge(a, b, source_names=["app", "vault"])
    assert [(r["source"], r["action"]) for r in merged] == [("vault", "y"), ("app", "x")]
