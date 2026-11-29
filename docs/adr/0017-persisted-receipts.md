# ADR-0017: Receipts are stored with every text that may go back to the model

Status: accepted (2026-11-24)

## Context

Chat history, recorded facts and client corrections are sent to the model again in later turns.
Between turns they live in the app database as plain text. Re-sealing them on load would let any
code that can write the database put text past the LLM boundary.

## Decision

Every stored text that may be sent to the model is stored together with its provenance and its HMAC
receipt (`message.text/receipt/provenance`, `fact.value/value_receipt/value_provenance`).
`casepal_core.sealed.restore()` rebuilds the sealed object without creating trust: the LLM wrapper
re-verifies the receipt, so an edited row is refused at the boundary (tested). Individual tool
arguments are sealed by `LLMClient.tool_arguments()` inside `casepal_llm`, the only place allowed to
seal model output.

## Consequences

Rotating the receipt key invalidates stored history; a key rotation therefore needs a
re-verification job (planned with M9 key management). Tampering with stored case text cannot leak
raw data to the model.
