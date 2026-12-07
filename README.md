# CasePal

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
| M3 Cases, secure links, OTP, intake entry app | done |
| M4 Intake agent, Kündigung template, chat, summary | done |
| M5 Documents: scan, OCR, redaction, cross-check | done |
| M6 Legal sources and search index | done |
| M7 Analysis, citation verification, report | done |
| M8 Staff panel, Entra ID, audit, retention, export API | done |
| M9 Bicep infrastructure and deployment pipeline | done |

## Local development

Requirements: [uv](https://docs.astral.sh/uv/), Docker. Python 3.12 is installed by uv.

```bash
cp .env.example .env            # fill in the local-only passwords
uv sync --all-packages          # create .venv with all workspace packages
uv run pytest                   # all tests (unit, architecture, leak suite)
uv run pytest -m leak           # leak suite only (loads de_core_news_lg, ~10 s)
uv run pytest -m "not slow"     # fast tests without the spaCy model
uv run ruff check . && uv run ruff format --check . && uv run mypy

docker compose up --build       # + intake-web on http://localhost:3000, Mailpit on :8025
curl http://localhost:8000/healthz

# Web (Node 22 + pnpm)
pnpm install && pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

### Demo

`scripts/demo.sh up` starts the stack, loads the legal sources once and creates a synthetic
Kündigung case dated relative to today; the presenter's sheet is written to `.data/demo/HANDOUT.md`.
`scripts/demo.sh case` makes a fresh case, `status` and `reset` do what they say. `save-report`
keeps the rehearsal's report as a fallback, and `offline` runs the demo with a scripted model
(no model endpoint needed; `online` switches back). The presenter's script is
[docs/demo.md](docs/demo.md).

### Trying the client entry locally

```bash
TOKEN=$(uv run python -m casepal_api.devtoken --oid lawyer-1 --role HandlingLawyer)
# create a case, add the client and a contact, create the link (synthetic data only)
curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json"   -d '{"reference":"2026/0001"}' localhost:8000/staff/cases
# POST /staff/cases/{id}/participants  {"entity_type":"PERSON","role":"MANDANT","value":"…"}
# POST /staff/cases/{id}/participants  {"entity_type":"EMAIL","role":"MANDANT","value":"…"}
# POST /staff/cases/{id}/invitations   {"recipient":"[PERSON_1]","channel":"email","destination":"[EMAIL_1]"}
# open the returned link; the code arrives in Mailpit (http://localhost:8025)
```

### Legal sources (public data)

```bash
docker compose exec worker python -m casepal_legal ingest --source gii   # ~15 laws, 1-2 min
docker compose exec worker python -m casepal_legal ingest --source neuris --limit 40
docker compose exec worker python -m casepal_legal ingest --source oldp --limit 8  # token: CASEPAL_OLDP_API_TOKEN
docker compose exec worker python -m casepal_legal norm KSchG 4
docker compose exec worker python -m casepal_legal search "Anhörung des Betriebsrats"
docker compose exec worker python -m casepal_legal stats
uv run pytest -m live libs/casepal_legal   # live contract checks (nightly in CI)
```

The worker also runs the ingestion nightly (`CASEPAL_LEGAL_INGEST_CRON`).

### Staff panel (M8)

```bash
docker compose up -d --build staff-web          # http://localhost:3001
uv run python -m casepal_api.devtoken --oid lawyer-1 --role HandlingLawyer   # paste on /login
uv run python -m casepal_api.devtoken --oid admin-1 --role Admin
uv run python -m casepal_api.devtoken --oid dms-1 --role Export.Read --app   # DMS integration
curl -H "Authorization: Bearer $DMS" http://localhost:8000/export/v1/packages
```

In Azure the panel signs in with Microsoft Entra ID (`NEXT_PUBLIC_STAFF_AUTH=entra`).

### Analysis report

After the client confirms the summary, the worker prepares the report. As handling lawyer:

```bash
GET  /staff/cases/{id}/reports                       # status
GET  /staff/cases/{id}/reports/{rid}?view=real       # JSON with real names (audited)
GET  /staff/cases/{id}/reports/{rid}/export.pdf?view=real
GET  /staff/cases/{id}/reports/{rid}/export.docx
PUT  /staff/cases/{id}/bundesland  {"bundesland": "HH"}
uv run pytest -m eval tests/eval -s -p no:logging  # eval set → .data/eval-report.json
```

A real Azure OpenAI endpoint is optional: set `CASEPAL_LLM_PROVIDER=azure` and the endpoint and
deployment names in `.env`, then sign in with `az login` (managed identity / `DefaultAzureCredential`).

## Deployment

Azure (Germany West Central) with Bicep and GitHub Actions (OIDC): see
[docs/deployment.md](docs/deployment.md) and ADR-0023.

## Repository layout

```
libs/casepal_core     settings, sealed text types, prompt registry, PII-safe logging
libs/casepal_llm      the only place model calls are made; leak interceptor; mock backend
services/api          FastAPI: staff API, client links/OTP/sessions, intake gate, review queue
apps/intake-web       Next.js client intake (link entry, code, chat, summary, confirmation)
apps/staff-web        Next.js staff panel (cases, reveal, reports, export, audit, admin)
config/templates/     case-type templates (facts, hints, document checklist)
services/worker       worker image: documents (Tesseract) + nightly legal ingestion
libs/casepal_docs     storage, malware scan, text/OCR extraction, redaction
libs/casepal_legal    legal source adapters, ingestion, SearchIndex (pgvector / Azure AI Search)
services/vault        pseudonym vault: envelope encryption, blind index, reveal, shredding
services/pseudonymizer  Presidio + de_core_news_lg + German recognisers, Azure PII (+ CI replay)
config/               generalisation buckets, PII keep-list, legal sources (config, not code)
prompts/<locale>/     versioned prompts (the only source of TrustedPrompt)
tests/architecture    static rules for the LLM boundary
tests/leak            leak suite and synthetic corpus
infra/                postgres init (local); Bicep (infra/bicep), Entra scripts (infra/entra)
docs/                 architecture and ADRs
```

## Rules

- Never put real client data in fixtures, prompts, logs, commits or examples. Use the clearly
  synthetic data in `tests/leak/corpus/`.
- Never call a model outside `libs/casepal_llm`. The architecture tests fail the build.
