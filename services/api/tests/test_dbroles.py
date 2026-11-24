from __future__ import annotations

import pytest

from casepal_api.dbroles import run, statements

ROLES = {
    "api": {"name": "cp-prod-api", "oid": "00000000-0000-0000-0000-00000000000a"},
    "worker": {"name": "cp-prod-worker", "oid": "00000000-0000-0000-0000-00000000000b"},
    "vault": {"name": "cp-prod-vault", "oid": "00000000-0000-0000-0000-00000000000c"},
}


def test_separate_databases_and_roles() -> None:
    sql = [(db, s) for db, s, _ in statements(ROLES)]
    assert ("postgres", "REVOKE ALL ON DATABASE casepal_vault FROM PUBLIC") in sql
    assert ("postgres", 'GRANT CONNECT ON DATABASE casepal_vault TO "cp-prod-vault"') in sql
    vault_grants = [s for db, s in sql if "casepal_vault" in s and "GRANT" in s]
    assert all("cp-prod-api" not in s and "cp-prod-worker" not in s for s in vault_grants)
    assert ("casepal_app", 'GRANT "cp-prod-api" TO "cp-prod-worker"') in sql
    assert ("casepal_app", "CREATE EXTENSION IF NOT EXISTS vector") in sql


def test_principals_are_created_idempotently_with_parameters() -> None:
    executed: list[tuple[str, str, dict[str, str]]] = []
    run(lambda db, s, p: executed.append((db, s, dict(p))), ROLES)
    creates = [e for e in executed if "pgaadauth_create_principal_with_oid" in e[1]]
    assert len(creates) == 3
    assert all("WHERE NOT EXISTS" in s for _, s, _ in creates)
    assert creates[0][2] == {"name": "cp-prod-api", "oid": ROLES["api"]["oid"]}


def test_role_names_are_validated() -> None:
    bad = {**ROLES, "api": {"name": 'x"; DROP DATABASE casepal_app; --', "oid": "1"}}
    with pytest.raises(ValueError, match="role name"):
        statements(bad)
