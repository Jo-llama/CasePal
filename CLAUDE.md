# casepal — notes for Claude Code

Read `docs/architecture.md` and `docs/adr/` before changing design-relevant code.

## Hard rules
- No raw personal data (client, employer, third parties) may reach a model. Model calls only via
  `casepal_llm.LLMClient`; content only as `TrustedPrompt`, `VerifiedPseudonymisedText`,
  `ModelOutput` (or `PublicLegalText` for embeddings). Never add a way to pass a plain `str`.
- `seal_pseudonymised` may only be called by the pseudonymiser after a clean second scan;
  `tests/architecture` enforces who may call which `seal_*`.
- Only synthetic data in fixtures, prompts, logs, commits and examples.
- Log with `casepal_core.logging.get_logger`; only allowlisted keys with matching patterns are
  emitted. Never log message bodies, document text or exception messages.
- Every requirement in brief §2 gets a test first; leak-suite scenarios go in `tests/leak/`.
- Work milestone by milestone; stop after each one and report.
- Pseudonymisation rules are config: `config/pii/policy.yaml` (keep-list), `config/generalisation.yaml`.
- FastAPI modules with dependencies defined in closures must not use `from __future__ import annotations`.

## Commands (run inside WSL: `wsl.exe -e bash -lc 'cd ~/code/Jo-llama/CasePal && …'`)
- `uv sync --all-packages`
- Web: Node lives in `~/.local/node/bin` inside WSL; `pnpm install`, `pnpm lint|typecheck|test|build`
- Next.js 16: read `apps/intake-web/node_modules/next/dist/docs/` before using unfamiliar APIs
- `uv run pytest` / `uv run pytest -m leak` / `uv run pytest -m "not slow"`
- Leak report (synthetic data only): `.data/leak-report.json` after a leak run
- `uv run ruff check . && uv run ruff format --check . && uv run mypy`
