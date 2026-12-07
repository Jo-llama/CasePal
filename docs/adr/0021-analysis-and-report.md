# ADR-0021: Analysis engine, public sources in prompts, report

Status: accepted (2026-11-24)

## Decision

- **The pipeline runs after the client confirms the summary** (job queue `analysis`). The
  handling lawyer can run it again. Steps:
  1. **Facts:** the current recorded facts, pseudonymised, with receipts. The report records which
     ones the client confirmed.
  2. **Prüfungspunkte (claim bases and defences):** chosen in code from the issue catalogue
     (`config/legal/issues/<template>.yaml`). An issue is chosen if it is `always`, if one of its
     pattern triggers matches a recorded fact, or by the tenure rule. The model does not choose
     the legal framework, so the choice is explainable and the eval set can test it.
  3. **Sources per issue:**
     - the catalogue norms, looked up exactly (every Absatz, with Stand);
     - plus up to 3 decisions and 2 further norms, found through the issue's public query text.
       Case text is never used as a search query.
  4. **One model call per issue (`purpose=analysis_issue`):** the model writes a Gutachten through
     the strict `gutachten` tool (obersatz, voraussetzungen, subsumtion, ergebnis, konfidenz,
     offene_fragen).
  5. **Citation check in code (ADR-0011):**
     - every § or Art. reference, Aktenzeichen and ECLI is resolved in the index;
     - every quotation must be in a provided chunk;
     - anything unverified is shown as "nicht verifiziert" and counted under the gaps.
  6. **Computed in code:** the Tatbestand (chronological, undisputed separated from disputed or
     unclear facts, the client's questions listed apart), the deadlines (ADR-0012), risks, gaps
     and the "not covered" list.
- **Fassung check against the Stichtag (added 2026-12-06):** the index holds only the current
  version of each law (ADR-0020), but a case may need the law as it stood on an earlier date. The
  catalogue names the fact that gives that date (`stichtag`, for Kündigung: `zugang_datum`).
  Code (`casepal_legal.fassung`, never the model) compares each cited law's Stand with it:
  - **after the Stichtag:** the law changed since; the text may differ;
  - **up to 24 months before:** GII's Stand is the date of the latest *amending law*, not the
    date it took effect, so the amendment may have taken effect only after the Stichtag;
  - **no parseable Stand, or no Stichtag recorded:** reported as not checked, never passed
    silently.

  Flagged laws are marked "Fassung zum Stichtag prüfen" in the sources and get one gap each. The
  Stand applies to the whole law, not a single §, so a flag means "may differ", and the lawyer
  checks the version. It does not supply the old text.

  Since ADR-0024 the index keeps superseded versions from the day it first sees a new Stand.
  Statutes are then retrieved, and § references checked, in the version in force on the
  Stichtag; such sources show "Fassung bis …". The check above runs on the version used, so a
  flag remains wherever no stored version covers the Stichtag.
- **Public legal text in case prompts (change to ADR-0002):**
  - Where it is allowed: `LLMClient` accepts `PublicLegalText` in chat messages only for purposes
    listed in `PUBLIC_SOURCE_PURPOSES` (`analysis_issue`), and only with a valid receipt and scope
    `public`.
  - What must happen first: retrieved chunks are sealed for a case only by
    `Retriever.case_sources`, which first checks each chunk against the case dictionary (the vault
    blind-index match). A chunk that names a person or company of this case is excluded and
    counted. Otherwise public text could re-link pseudonyms.
  - What stays the same: everything else in ADR-0002. Plain strings are still refused everywhere.
- **The api may call the vault's `match`** (spans and pseudonym tokens of known values in a
  given text, never real values) to run that check. Like the pseudonymiser, it can thereby test
  whether a guessed value belongs to a case; the call is limited by the per-caller allowlist and
  moves to managed-identity authentication in M9.
- **The report is stored pseudonymised** in the app database. Real values are filled in only
  when the handling lawyer views or exports it with `view=real`; the vault audits that reveal.
  Assistants get the pseudonymised view. Export formats are PDF (fpdf2 with the DejaVu font) and
  DOCX (python-docx).
- **Deadline alert:** when the date of receipt is recorded (by an agent tool or a client
  correction), the Klagefrist is computed. A remaining time of 7 days or less, or an expired
  deadline, creates a `CaseAlert` for the lawyer. The Bundesland of the labour court is set by
  the lawyer or detected from the generalised location. If it is unknown, only nationwide
  holidays count, which can only make the deadline earlier.
- **Eval set:** 26 synthetic cases (`eval/kuendigung/cases.yaml`) over an offline snapshot of the
  catalogue norms (`eval/legal_snapshot.json`, public statute text).
  - Pipeline layer: issue recall and precision, expected norms among the sources, and deadline
    dates and warnings, as hard gates. It runs in every CI run and in the `eval` workflow.
  - Model layer: with a real deployment, citation accuracy ≥ 0.9 and cited-norm recall ≥ 0.7.
    It runs in the `eval` workflow when prompts, catalogue, analysis or model code change.
- **Mock model:** without Azure, the mock answers analysis requests with a `[MOCK]` Gutachten
  that cites the first two sources. It is clearly marked, so no one mistakes it for analysis.

## Consequences / known limits

- The quality of the subsumption depends on the model. Only citations and quotes are verified
  automatically, not the legal reasoning; the lawyer remains responsible.
- Issue triggers are keyword patterns over pseudonymised facts. A missed trigger means an issue
  is not examined. The eval set measures this, and the always-issues cover the core checks.
- The catalogue is one file per case type (Kündigung only in the MVP).
- The eval's model layer is meaningful only with a real deployment. With the mock, its numbers
  are reported but not used as gates.
