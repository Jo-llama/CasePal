"""Postgres roles for the managed identities (Azure, ADR-0004, ADR-0023). Idempotent.

Runs as the ``casepal-db-roles`` Container Apps job inside the VNet with the ``dbadmin``
managed identity (an Entra administrator of the server):

* one Entra-backed login role per service identity (``pgaadauth_create_principal_with_oid``);
* ``casepal_app``: api owns the schema (migrations), worker is a member of api;
* ``casepal_vault``: only the vault identity; nobody else may connect (separate role, ADR-0004);
* the ``vector`` extension (needs admin rights).

Environment: CASEPAL_PG_HOST, CASEPAL_DB_ADMIN_ROLE, CASEPAL_DB_ROLES (JSON
``{"api": {"name": ..., "oid": ...}, "worker": ..., "vault": ...}``),
CASEPAL_MANAGED_IDENTITY_CLIENT_ID.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Mapping

from casepal_core.service_auth import POSTGRES_SCOPE, ManagedIdentityToken

Execute = Callable[[str, str, Mapping[str, str]], None]  # (database, sql, params)


_CREATE_PRINCIPAL = (
    "SELECT pgaadauth_create_principal_with_oid(%(name)s, %(oid)s, 'service', false, false)"
    " WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %(name)s)"
)


def _quoted(name: str) -> str:
    if not name.replace("-", "").replace("_", "").isalnum():
        raise ValueError("unexpected role name")
    return '"' + name + '"'


def statements(roles: Mapping[str, Mapping[str, str]]) -> list[tuple[str, str, dict[str, str]]]:
    api, worker, vault = (_quoted(roles[k]["name"]) for k in ("api", "worker", "vault"))
    out: list[tuple[str, str, dict[str, str]]] = [
        ("postgres", _CREATE_PRINCIPAL, {"name": roles[k]["name"], "oid": roles[k]["oid"]})
        for k in ("api", "worker", "vault")
    ]
    out += [
        ("postgres", "REVOKE ALL ON DATABASE casepal_app FROM PUBLIC", {}),
        ("postgres", "REVOKE ALL ON DATABASE casepal_vault FROM PUBLIC", {}),
        ("postgres", f"GRANT CONNECT, TEMPORARY ON DATABASE casepal_app TO {api}, {worker}", {}),
        ("postgres", f"GRANT CONNECT ON DATABASE casepal_vault TO {vault}", {}),
        ("casepal_app", "CREATE EXTENSION IF NOT EXISTS vector", {}),
        ("casepal_app", f"GRANT USAGE, CREATE ON SCHEMA public TO {api}", {}),
        ("casepal_app", f"GRANT {api} TO {worker}", {}),
        ("casepal_vault", f"GRANT USAGE, CREATE ON SCHEMA public TO {vault}", {}),
    ]
    return out


def run(execute: Execute, roles: Mapping[str, Mapping[str, str]]) -> int:
    for database, sql, params in statements(roles):
        execute(database, sql, params)
    return 0


def main() -> int:  # pragma: no cover - runs only in Azure
    import psycopg

    host = os.environ["CASEPAL_PG_HOST"]
    admin = os.environ["CASEPAL_DB_ADMIN_ROLE"]
    roles = json.loads(os.environ["CASEPAL_DB_ROLES"])
    token = ManagedIdentityToken(
        POSTGRES_SCOPE, os.environ.get("CASEPAL_MANAGED_IDENTITY_CLIENT_ID") or None
    )

    def execute(database: str, sql: str, params: Mapping[str, str]) -> None:
        with psycopg.connect(
            host=host, dbname=database, user=admin, password=token(), sslmode="require",
            autocommit=True,
        ) as conn:  # fmt: skip
            conn.execute(sql, params)

    return run(execute, roles)


if __name__ == "__main__":
    sys.exit(main())
