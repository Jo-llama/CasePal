# ADR-0016: Single tenant; CasePal is not the system of record

Status: accepted (2026-11-24)

## Decision

One deployment per firm. Reports are exported to the firm's DMS / case management system, which holds the Handakte (§ 50 BRAO). After the configurable retention period (default 6 months after closure) CasePal crypto-shreds the case; only the audit log remains.

## Consequences

Retention in CasePal can stay short. An export API is part of M8.
