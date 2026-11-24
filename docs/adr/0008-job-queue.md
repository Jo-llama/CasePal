# ADR-0008: Postgres-backed job queue

Status: accepted (2026-11-24)

## Decision

Background jobs (documents, ingestion, analysis, retention) use procrastinate on Postgres. No Redis.

## Consequences

Fewer stateful components to secure; jobs are transactional with the data they change.
