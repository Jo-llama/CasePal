# ADR-0009: SearchIndex abstraction

Status: accepted (2026-11-24)

## Decision

One `SearchIndex` interface. Production: Azure AI Search (BM25 + vectors). Local: Postgres full-text search (`german` configuration) + pgvector, fused with reciprocal rank fusion. Both backends pass the same contract tests.

## Consequences

Local development needs no Azure; ranking may differ slightly between backends.
