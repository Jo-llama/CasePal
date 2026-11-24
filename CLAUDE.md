# CasePal — notes for Claude Code

Read `docs/architecture.md` and `docs/adr/` before changing design-relevant code.

## Hard rules
- No raw personal data (client, employer, third parties) may reach a model. Model calls only via
  `casepal_llm.LLMClient`; content only as `TrustedPrompt`, `VerifiedPseudonymisedText`,
  `ModelOutput`; `PublicLegalText` for embeddings and, in analysis requests only
  (`PUBLIC_SOURCE_PURPOSES`), for retrieved sources sealed by `Retriever.case_sources` after
  the case-dictionary check (ADR-0021). Never add a way to pass a plain `str`.
- `seal_pseudonymised` may only be called by the pseudonymiser after a clean second scan;
  `tests/architecture` enforces who may call which `seal_*`.
- Only synthetic data in fixtures, prompts, logs, commits and examples.
- Staff-side reveals carry the user's bearer as `Principal.proof`; the vault verifies it and the
  case owner binding (ADR-0022). Never add a reveal path for staff without proof.
- Audit with `AppAudit` / the vault sink: IDs, codes and pseudonyms only (validated).
- No keys or secrets in code or config: Azure access via managed identities
  (`casepal_core.service_auth`); deployed settings refuse static tokens (ADR-0023).
- Product name in prose/UI: CasePal. Identifiers (packages, env vars, services) stay lowercase.
- Log with `casepal_core.logging.get_logger`; only allowlisted keys with matching patterns are
  emitted. Never log message bodies, document text or exception messages.
- Every requirement in brief §2 gets a test first; leak-suite scenarios go in `tests/leak/`.
- Work milestone by milestone; stop after each one and report.
- Pseudonymisation rules are config: `config/pii/policy.yaml` (keep-list), `config/generalisation.yaml`.
- Legal: sources in `config/legal/sources.yaml`, Prüfungspunkte in `config/legal/issues/`.
  Deadlines and citation checks are code, never model output (ADR-0011, ADR-0012).
- FastAPI modules with dependencies defined in closures must not use `from __future__ import annotations`.

## Commands (run inside WSL: `wsl.exe -e bash -lc 'cd ~/code/Jo-llama/CasePal && …'`)
- `uv sync --all-packages`
- Web: Node lives in `~/.local/node/bin` inside WSL; `pnpm install`, `pnpm lint|typecheck|test|build`
  (apps: `intake-web` on :3000, `staff-web` on :3001)
- Next.js 16: read `apps/intake-web/node_modules/next/dist/docs/` before using unfamiliar APIs
- `uv run pytest` / `uv run pytest -m leak` / `uv run pytest -m "not slow"`
- Eval set: `uv run pytest -m eval tests/eval -s -p no:logging` → `.data/eval-report.json`
- Leak report (synthetic data only): `.data/leak-report.json` after a leak run
- `uv run ruff check . && uv run ruff format --check . && uv run mypy`
- Bicep: `az bicep build --file infra/bicep/main.bicep && az bicep lint --file infra/bicep/main.bicep`
  (no Azure access needed); deployment runbook: `docs/deployment.md`
