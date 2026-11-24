# ADR-0005: Re-identification only at presentation

Status: accepted (2026-11-24)

## Decision

LLM output contains pseudonyms. The api calls `vault.reveal(case, tokens, principal)` when rendering. Allowed principals: the handling lawyer of the case, and the client session of the same case (own chat view). Every reveal is audited. Streams are buffered so a token split across chunks is never shown partially. Unknown tokens are shown as-is and flagged.

## Consequences

The model never sees the mapping. Assistants never see real data.
