# ADR-0012: Deadlines calculated in code

Status: accepted (2026-11-24)

## Decision

Deadlines (e.g. § 4 KSchG, three weeks from receipt) are computed with §§ 187 I, 188 II, 193 BGB and Bundesland holidays, never by the model. A short remaining deadline raises an urgent alert for the lawyer as soon as the date of receipt is recorded. Every deadline is labelled "to be confirmed by the lawyer". The client is not given deadline advice.

## Consequences

Deterministic and testable; RDG-safe.
