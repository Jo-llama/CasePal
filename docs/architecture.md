# CasePal — architecture overview

CasePal is a secure client-intake tool for a German law firm. A client (Mandant) is invited by the
handling lawyer, talks to an intake agent that collects the facts of the case, uploads documents,
and confirms a summary. An analysis engine then produces working material for the lawyer. The
client never receives legal advice from the system (RDG).

The single most important property: **no raw personal data — of the client, the employer or any
third party — ever reaches an LLM.**

## Deployment model

- **Single-tenant**: one deployment, one Entra ID tenant and one key hierarchy per firm.
- Azure, Germany West Central. Azure OpenAI only as a Data Zone EU deployment.
- CasePal is **not the system of record**. The report is exported to the firm's DMS / case
  management system; after the retention period CasePal keeps only the audit log (which holds no
  personal data).

## Components

| Component | Responsibility | Holds |
|---|---|---|
| `apps/intake-web` | Public client intake (token + OTP), streaming chat | — |
| `apps/staff-web` | Staff panel behind Entra ID | — |
| `services/api` | Cases, links, OTP, intake chat (SSE), staff API, reports | `app` DB credentials |
| `services/pseudonymizer` | Presidio + German spaCy + German recognisers, Azure AI Language PII adapter, replacement, generalisation, second scan, fail-closed | receipt signing key |
| `services/vault` | Pseudonym mapping, blind index, encrypted raw values and raw messages, `reveal()` | `vault` DB credentials, KEK access |
| `services/worker` | Document pipeline, legal ingestion, analysis, retention | — |
| `libs/casepal_llm` | **The only place model calls are made**; leak interceptor sits here | model endpoint |

## Data stores

- `app` database — cases, messages, facts, reports. Only pseudonymised / generalised content.
- `vault` database — separate database, separate role, per-case DEK wrapped by a Key Vault key.
- `legal` schema — public legal sources and chunks.
- `audit` schema — append-only, hash-chained, mirrored to immutable blob storage.
- Blob storage — originals (encrypted with the case DEK, handling lawyer only) and redacted copies.

## The LLM boundary

`casepal_llm.LLMClient` accepts message parts of exactly three types:

1. `TrustedPrompt` — loaded from the versioned `prompts/` directory and re-verified against it.
2. `VerifiedPseudonymisedText` — issued only by the pseudonymiser after a clean second scan,
   carrying an HMAC receipt bound to the case.
3. `ModelOutput` — text the model produced earlier for the same case (sealed by the wrapper).

Anything else — in particular a plain `str` — raises `BoundaryViolation` before any network call.
Imports of model SDKs outside `casepal_llm` are forbidden by an architecture test.

The leak interceptor wraps the backend (the wire level), records every string that would be sent,
and the leak suite fails on any planted value (normalised: case, umlauts, spacing).

## Pseudonymisation rules

- Structured capture first; every person, organisation, address and identifier gets a stable
  pseudonym with a role label (`[PERSON_1]`, `[ARBEITGEBER_1]`, `[VORGESETZTER_1]`, `[IBAN_1]`).
- **Employer data is treated like personal data**: name, group companies, brands, addresses,
  web / email domains, managers' and HR contacts are pseudonymised.
- Quasi-identifiers are generalised: industry → broad sector, head count → buckets that preserve
  legal thresholds (§ 23 KSchG, BetrVG, § 17 KSchG), location → Bundesland (kept: holidays and
  jurisdiction), date of birth → age.
- Dates, deadlines, amounts and durations are kept.
- Detectors: dictionary (from structured capture, via blind index) ∪ Presidio ∪ Azure AI Language
  PII. Any detector unavailable → fail closed. Residual hit on second scan → fail closed.
- Documents: the LLM receives **pseudonymised text only**. The redacted image copy is for human
  viewers. Originals only for the handling lawyer.

## Who sees what

| Principal | Real data | Pseudonymised data | Originals |
|---|---|---|---|
| Handling lawyer | own cases | own cases | own cases |
| Assistant | — | assigned cases | — |
| Admin | — | — | — |
| Client session | own case (own chat view) | — | — |

Every reveal writes an audit event.

## Detectors in CI (ADR-0003)

The Azure AI Language PII adapter is built with the pipeline and is **required** in every deployed
environment. CI uses a replay detector with recorded Azure responses for the synthetic corpus; a
nightly job runs the corpus against the real Azure endpoint and fails on drift. The fail-closed path
is tested by making the replay detector report itself unavailable.

## Milestones

| # | Milestone |
|---|---|
| M0 | Plan, ADRs, this document |
| M1 | Repo skeleton, docker-compose, CI, LLM wrapper with leak interceptor, mock LLM |
| M2 | Pseudonymiser, vault, second scan, fail-closed, review queue, leak suite v1 |
| M3 | Case creation, structured capture, one-time links, OTP, sessions (dev OIDC stub); first Next.js app |
| M4 | Intake agent, Kündigung template, chat UI, `record_fact` / `request_document`, client re-identification |
| M5 | Documents: malware scan, OCR, pseudonymised text, rasterised redaction |
| M6 | Legal source ingestion and search index |
| M7 | Analysis engine, citation verification, deadlines, report, PDF/DOCX export, eval set |
| M8 | Staff panel: Entra ID, roles, reveal, audit, retention, export API |
| M9 | Bicep infrastructure and deployment pipeline |

## Status after M2 — known gaps (tracked)

- **Azure replay recording is hand-authored** (`services/pseudonymizer/recordings/`). It must be
  replaced by the first real nightly run (`azure_drift --update`) once Azure exists (M9). The
  nightly workflow is skipped until the Azure repository variables are set, so this gap stays
  open until a run actually happens (a skipped run is not a pass).
- **Service-to-service auth** uses per-caller bearer tokens locally; M9 replaces them with Entra
  tokens of managed identities. The endpoint allowlist per caller stays.
- **Reveal authorisation** uses `StaticAccessPolicy`; M8 backs it with Entra app roles and case
  assignments. The vault currently trusts the api to name the principal; M8 makes the vault verify
  the user's token itself.
- **Audit** goes to the log (`LogAuditSink`, IDs and pseudonyms only) until the append-only audit
  table in M8.
- **Over-pseudonymisation** is preferred to leaks: a surname that is also a common noun ("Koch")
  is replaced everywhere in that case once registered. Measured via the leak report.
- **The gate is not yet exposed** through an HTTP endpoint; that happens with the intake chat (M4).

## Status after M3 — client entry and known gaps

Flow: the handling lawyer creates a case (`POST /staff/cases`), captures participants and
identifiers (real values go to the vault, the app DB keeps token/type/role), and creates a link
(`POST /staff/cases/{id}/invitations`). The API returns the link **once**; the lawyer sends it.
The link carries a 256-bit token in the URL **fragment** (`/i#…`), so it never reaches server logs
or Referer headers; the page reads it once and removes it from the address bar. The one-time code
goes through the second channel to the contact stored in the vault (contact reveal, audited).

- **Staff authentication** uses signed dev tokens with Entra-shaped claims (`oid`, `roles`);
  Entra ID OIDC replaces the authenticator in M8. Without a dev key, all staff requests fail.
- **Lawyer UI**: none yet (API only); the staff panel is M8.
- **SMS/e-mail delivery**: Mailpit or a file outbox locally; Azure Communication Services in M9.
- **IP-level rate limiting** is left to Front Door WAF (M9); per-invitation limits and lockout are
  enforced in the API.
- **Staff and intake routes share one API service.** Front Door must route only `/intake/*` from
  the public intake hostname (M9).
- **CSP** still allows inline scripts (Next.js); a nonce-based CSP comes with M9 hardening.
- **Vault trusts the API's principal claim** (`TrustedCallerPolicy`) until M8.

## Status after M4 — intake agent

One turn: client text → gate (raw to vault, pseudonymise, fail closed) → model with system prompt,
template, current state (facts, open points, requested documents) and history → tool calls
(`record_fact`, `request_document`, validated against the template) → answer streamed to the client
over SSE, re-identified for the client's own view only. Stored texts keep their receipts
(ADR-0017); summary, correction and confirmation follow ADR-0018.

Known gaps:
- **Documents** are requested but cannot be uploaded yet (M5); facts from documents follow in M5.
- **Advice in model replies** is prevented by the system prompt only; measured by the eval set (M7).
- **One API instance** assumed for per-case turn locking (an in-process lock); a database lock is
  needed before scaling out (M9).
- **EN/PL prompts and UI** fall back to German; translations follow.
- **Deadline alerts** for the lawyer (§ 4 KSchG) are computed in M7 from the recorded dates.

## Status after M5 — documents

Upload → type/size check → original encrypted with a per-document key (wrapped by the vault) →
worker: malware scan → text layer or OCR → every page through the pseudonymiser (fail closed) →
pseudonymised page text + rasterised redacted copy → the agent cross-checks the pages against the
client's account. See ADR-0019.

Known gaps:
- Scans: logos/signatures/handwriting are only redacted where OCR found text (ADR-0019).
- Defender for Storage quarantine flow and Azure Document Intelligence OCR are wired in M9; locally
  the stub scanner (EICAR) or ClamAV (`--profile clamav`) and Tesseract run.
- Tesseract is not installed in the development WSL; the OCR test runs in CI and the worker image.

## Status after M6 — legal sources and search index

`libs/casepal_legal`: adapters (Gesetze im Internet, NeuRIS, Open Legal Data, EUR-Lex stub) →
chunks per § / Absatz and per decision section → embeddings via the LLM wrapper
(`PublicLegalText`) → `SearchIndex` (pgvector locally, Azure AI Search when deployed, RRF
hybrid). Nightly ingestion on the worker (queue `legal`); `python -m casepal_legal` for manual
runs and lookups. Case content can query the index only through `Retriever.search` with a sealed
query. See ADR-0009 and ADR-0020.

Known gaps:
- Retrieved chunks must be matched against the case dictionary before they enter an analysis
  prompt (M7, ADR-0020).
- Landesrecht, commentary literature and EU law (stub) are not covered; reports must say so.
- Open Legal Data needs `CASEPAL_OLDP_API_TOKEN` for more than 100 requests per day.
- The Azure AI Search contract runs only once the Azure environment exists (M9).

## Status after M7 — analysis and report

Confirmation → job `analysis` → Prüfungspunkte from the issue catalogue (code) → per issue: exact
norms + public-query retrieval → case-dictionary check → Gutachten via the `gutachten` tool →
citation check in code → Tatbestand, deadlines, risks, gaps in code → pseudonymised report.
Staff API: `POST|GET /staff/cases/{id}/reports`, `GET …/reports/{rid}?view=pseudonymised|real`,
`…/export.pdf|docx`, `PUT …/bundesland`, `GET …/deadlines`, `GET …/alerts`. See ADR-0021.

Known gaps:
- Only citations and quotes are verified automatically, not the reasoning; real-model quality is
  measured by the eval model layer once an Azure deployment exists (M9).
- Issue selection by keyword triggers (measured by the eval set); Kündigung catalogue only.
- No staff UI yet: reports are reached through the staff API (M8 builds the panel).

## Status after M8 — staff panel, Entra ID, audit, retention, export

`apps/staff-web` (separate app, port 3001 locally): cases, participants and links, facts and
transcript (real names on demand for the handling lawyer), documents (redacted / original),
reports (Gutachten with citation status, PDF/DOCX), DMS release, deadlines and alerts, Bundesland,
close / reopen, case audit; admin page with global audit and chain verification. Staff tokens are
verified by the api *and* the vault; every reveal requires the case's bound lawyer. Append-only,
hash-chained audit in both databases; nightly purge after the retention period; export API for
the DMS. See ADR-0022.

Known gaps:
- Vault audit rows are not yet mirrored to blob storage; WORM policies and managed identities
  come with the Azure deployment (M9).
- Lawyer handover is designed (owner rebinding) but has no endpoint yet.
- The vault accepts the api's token audience (forwarded delegated token); on-behalf-of in M9.

## Status after M9 — Azure deployment

`infra/bicep` (main template, modules, per-environment parameters), `infra/entra` (app
registrations, service roles), `.github/workflows/deploy.yml` (OIDC; base → secrets → images →
apps → database roles and migrations → private link approval → smoke tests), runbook in
`docs/deployment.md`. Code for Azure: managed-identity service auth and Postgres Entra login,
Azure Communication Services, Document Intelligence OCR, Defender quarantine scanning, vault audit
WORM mirror, cross-replica case locks, nonce-based CSP in both web apps. See ADR-0023.

Known gaps:
- Not yet deployed to a live subscription: templates compile and lint, Azure adapters are tested
  with fakes; the first deployment follows the runbook's verification list.
- Entra app registrations, Conditional Access and user role assignments are tenant administration
  (script + runbook), not part of the Bicep deployment.
