# ADR-0013: Append-only audit log

Status: accepted (2026-11-24)

## Decision

`audit.audit_event` is written by an INSERT-only role, each row hash-chained to the previous one, and mirrored to immutable (WORM) blob storage in Azure. Events contain IDs and pseudonyms only.

## Consequences

Tampering is detectable; the audit log survives case purge without holding personal data.
