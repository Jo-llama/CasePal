# ADR-0010: Intake agent with two strict tools

Status: accepted (2026-11-24)

## Decision

The agent has exactly `record_fact` and `request_document`, with strict JSON schemas validated server-side; facts are limited to template keys plus `other`. Client and document content is placed in delimited data blocks and the system prompt states it is data, not instructions. Bounded rounds, an explicit "I don't know" path, legal questions recorded for the lawyer and never answered. Templates are YAML in `config/templates/`.

## Consequences

Prompt injection cannot add tools or change the template; new case types are config changes.
