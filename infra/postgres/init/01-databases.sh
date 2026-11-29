#!/bin/bash
# Local only. Creates the app and vault databases with separate roles (ADR-0004).
# The app role cannot connect to the vault database and vice versa.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username postgres \
  -v app_pw="$CASEPAL_APP_DB_PASSWORD" -v vault_pw="$CASEPAL_VAULT_DB_PASSWORD" <<'SQL'
CREATE ROLE casepal_app LOGIN PASSWORD :'app_pw';
CREATE ROLE casepal_vault LOGIN PASSWORD :'vault_pw';

CREATE DATABASE casepal_app OWNER casepal_app;
CREATE DATABASE casepal_vault OWNER casepal_vault;

REVOKE ALL ON DATABASE casepal_app FROM PUBLIC;
REVOKE ALL ON DATABASE casepal_vault FROM PUBLIC;
GRANT CONNECT ON DATABASE casepal_app TO casepal_app;
GRANT CONNECT ON DATABASE casepal_vault TO casepal_vault;
SQL

psql -v ON_ERROR_STOP=1 --username postgres --dbname casepal_app <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
SQL
