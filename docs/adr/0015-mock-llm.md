# ADR-0015: Scripted mock LLM

Status: accepted (2026-11-24)

## Decision

A deterministic scripted backend implements the same backend protocol as the Azure backend and is used in all CI tests. The leak interceptor wraps whichever backend is active. A real Azure OpenAI endpoint is optional via `.env`.

## Consequences

CI is fast and makes no external model calls; prompt quality is measured separately by the eval suite.
