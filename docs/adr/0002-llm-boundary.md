# ADR-0002: Type-enforced LLM boundary

Status: accepted (2026-11-24)

## Context

The brief requires that no code path sends raw client text or documents to the model.

## Decision

`libs/casepal_llm` is the only package allowed to import a model SDK or call a model endpoint (architecture test). Its `LLMClient` accepts only `TrustedPrompt` (verified against `prompts/`), `VerifiedPseudonymisedText` (HMAC receipt issued by the pseudonymiser after a clean second scan, bound to the case) and `ModelOutput` (sealed by the wrapper). A plain `str`, a forged receipt or a receipt for another case raises `BoundaryViolation` before any network call. Embeddings accept `VerifiedPseudonymisedText` or `PublicLegalText` only. Since ADR-0021, analysis requests (`PUBLIC_SOURCE_PURPOSES`) may also carry `PublicLegalText` sources that were checked against the case dictionary before sealing.

## Consequences

A leak requires a pseudonymiser bug, not a forgotten call site, and the leak suite targets exactly that. The receipt key is shared between the pseudonymiser and services that run the wrapper; it is a Key Vault secret.
