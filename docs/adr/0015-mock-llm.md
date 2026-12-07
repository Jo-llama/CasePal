# ADR-0015: Scripted mock LLM

Status: accepted (2026-11-24)

## Decision

A deterministic scripted backend implements the same backend protocol as the Azure backend and is used in all CI tests. The leak interceptor wraps whichever backend is active. A real Azure OpenAI endpoint is optional via `.env`.

Addendum (2026-12-07): the mock can follow a script file (`CASEPAL_LLM_MOCK_SCRIPT`, TOML,
synthetic content only, e.g. `config/demo/kuendigung.toml`). It asks the script's questions in
order and records each answer through the normal tools, and returns a prepared assessment per
point of law. This runs the interview demo without a model endpoint (`scripts/demo.sh offline`).
The responder stays inside `casepal_llm`; everything above the backend (sealed types, receipts,
tool validation, deadlines, citation checks) runs unchanged. A script needs the mock provider,
and the mock is refused when deployed. Scripted assessments carry a visible demo note.

## Consequences

CI is fast and makes no external model calls; prompt quality is measured separately by the eval suite.
