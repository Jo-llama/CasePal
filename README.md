# casepal

Secure client intake for German law firms. A client is invited by the handling lawyer, talks to an
intake agent that collects the facts of the case, and confirms a summary; the lawyer receives a
report as working material. **No raw personal data ever reaches an LLM.** The system never gives
legal advice to the client (RDG).

- Architecture: [docs/architecture.md](docs/architecture.md)
- Decisions: [docs/adr/](docs/adr/README.md)

## Status

| Milestone | State |
|---|---|
| M0 Plan, ADRs | done |
| M1 Skeleton, compose, CI, LLM wrapper + leak interceptor | done |
| M2 Pseudonymiser, vault, fail-closed, leak suite v1 | done |
| M3 Cases, secure links, OTP | next |
| M4–M9 | see architecture.md |

## Local development

Requirements: [uv](https://docs.astral.sh/uv/), Docker. Python 3.12 is installed by uv.

```bash
cp .env.example .env            # fill in the local-only passwords
uv sync --all-packages          # create .venv with all workspace packages
uv run pytest                   # all tests (unit, architecture, leak suite)
uv run pytest -m leak           # leak suite only (loads de_core_news_lg, ~10 s)
uv run pytest -m "not slow"     # fast tests without the spaCy model
uv run ruff check . && uv run ruff format --check . && uv run mypy

docker compose up --build       # postgres, azurite, mailpit, vault, pseudonymizer, api (mock LLM)
curl http://localhost:8000/healthz
```

A real Azure OpenAI endpoint is optional: set `CASEPAL_LLM_PROVIDER=azure` and the endpoint and
deployment names in `.env`, then sign in with `az login` (managed identity / `DefaultAzureCredential`).

## Repository layout

```
libs/casepal_core     settings, sealed text types, prompt registry, PII-safe logging
libs/casepal_llm      the only place model calls are made; leak interceptor; mock backend
services/api          FastAPI service; intake gate + review queue
services/vault        pseudonym vault: envelope encryption, blind index, reveal, shredding
services/pseudonymizer  Presidio + de_core_news_lg + German recognisers, Azure PII (+ CI replay)
config/               generalisation buckets, PII keep-list (config, not code)
prompts/<locale>/     versioned prompts (the only source of TrustedPrompt)
tests/architecture    static rules for the LLM boundary
tests/leak            leak suite and synthetic corpus
infra/                postgres init (local); Bicep from M9
docs/                 architecture and ADRs
```

## Rules

- Never put real client data in fixtures, prompts, logs, commits or examples. Use the clearly
  synthetic data in `tests/leak/corpus/`.
- Never call a model outside `libs/casepal_llm`. The architecture tests fail the build.
