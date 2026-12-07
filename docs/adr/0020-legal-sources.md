# ADR-0020: Legal sources — adapters, idempotent ingestion, sealed retrieval

Status: accepted (2026-11-24)

## Decision

- **One adapter per source** (`casepal_legal.adapters`), all yielding `LegalDocument`s with chunks:
  - **Gesetze im Internet**: `gii-toc.xml` → `xml.zip` per configured law → one chunk per
    § / Absatz (citation "§ 1 Abs. 2 KSchG"), Stand from the `standangabe`, deep link per §.
    The work ELI comes from NeuRIS. Parsing uses defusedxml (no entities, no DTD fetch).
  - **NeuRIS** (test phase): BAG decisions since 2010 for configured queries; sections
    (Leitsatz, Tenor, Tatbestand, Gründe …) split into windows of ≤ 1,800 characters on sentence
    boundaries. The API's `view.next` link drops the filters, so we build page URLs ourselves.
  - **Open Legal Data**: lower and state labour courts (`court__jurisdiction`), bounded by
    `date_after`, federal courts and NeuRIS-sourced entries skipped. The API ignores `ordering`
    and the `updated_date` filters (found 2026-12-06), so the watermark filters each item and
    never ends the crawl early. Pages of 500 keep the full listing near 50 requests, and the
    watermark never passes the crawl start (minus 10 minutes), so updates made during a crawl
    are picked up by the next one. A run that stops at `max_documents` stores a resume cursor
    (`legal.source_state.resume`: the decision date to go on from, with `date_before`) and the
    next run goes on from there; the cursor relies on the decision-date order, which every run
    checks, and is dropped (start over) when the order breaks. A case whose detail fails for a
    passing reason (truncated body, odd status) holds the watermark just below its update; a
    removed (404) or empty case does not. A cached detail counts only if it was fetched after the
    case's `updated_date`. Sections come from
    the `<h2>` headings. **ODbL: every chunk carries the attribution text**, and reports must
    show it (M7).
  - **EUR-Lex / Cellar**: stub. It reports `not_available`, and the report lists EU law as
    not covered.
  - Laws, section ranges, queries and limits are config (`config/legal/sources.yaml`).
- **Polite HTTP** for every source: token-bucket rate limit (NeuRIS 120/min against a documented
  600/min; Open Legal Data 60/min), exponential backoff with jitter on 429/5xx and transport
  errors (`Retry-After` honoured), an on-disk cache with ETag / Last-Modified, and a generic
  User-Agent with no personal contact data.
- **Idempotent ingestion**:
  - chunk id = hash(document key, locator); content hash covers text and metadata;
  - only changed chunks are embedded and written, and chunks gone from the source are deleted;
  - the watermark is saved only after a complete run, so a capped or partial run, or a source
    that fails after retries, repeats next time;
  - NeuRIS re-lists the last 180 days on every run, because decisions are published late.
  - the same decision from two sources is kept once (added 2026-12-07). The source filters
    above keep NeuRIS and Open Legal Data apart, but Open Legal Data does not always mark a
    federal decision as such. Decisions are therefore matched by ECLI (case-insensitive) when
    they are ingested, and `SOURCE_PRECEDENCE` (NeuRIS before Open Legal Data) decides which
    copy stays: a lower-ranked copy is skipped, or removed if it was indexed earlier, and
    counted as `duplicate_documents` in the run stats. Decisions without an ECLI, common in
    Open Legal Data, are not matched.
  - The run is scheduled nightly (procrastinate periodic task, queue `legal`, one run at a time)
    and can be started with `python -m casepal_legal ingest`.
- **Embeddings go through the LLM wrapper** as `PublicLegalText` (scope `public`), so the leak
  interceptor sees them too. One dimension (`CASEPAL_EMBEDDING_DIM`, default 1536) serves the
  model and the index; the pgvector column is fixed at migration time.
- **Sealed retrieval**: the rest of CasePal queries only through `Retriever.search`, which
  accepts `VerifiedPseudonymisedText` or `PublicLegalText` with a valid receipt. Pseudonym tokens
  are removed from the keyword query. An architecture test forbids importing the index backends
  outside `casepal_legal`. Reason: in production the search service (Azure AI Search) receives
  the query text and may keep it in diagnostic logs, so it must never see raw case text.
- **Index contract**: memory (always), pgvector (CI migrations job, local Postgres) and Azure AI
  Search (nightly, temporary index) run the same contract tests. Live checks against the three
  public sources run nightly, because NeuRIS warns that its API may change.

## Consequences / known limits

- **For M7: retrieved chunks are scanned against the case before entering a prompt.** A public
  decision could name the client's employer. Retrieved chunk text must therefore pass the case's
  dictionary match (vault blind index) and be replaced or dropped before it goes into an analysis
  prompt together with case facts. Otherwise public text could re-link pseudonyms.
- **Not covered:** Landesrecht, commentary literature, EU law (stub), and NeuRIS laws other than
  the "currently valid" version. The report must state these gaps.
- **GII has no change feed.** Each run downloads the configured laws (conditional GET) and the
  content hashes skip unchanged paragraphs. The BGB is limited to configured section ranges.
- **Without an Open Legal Data token** the source allows only 100 requests per day.
  `CASEPAL_OLDP_API_TOKEN` is needed for useful runs.
- **The HTTP cache does not survive a container restart in Azure** (added 2026-12-07). The worker
  keeps it in its home directory (`CASEPAL_LEGAL_CACHE_DIR`, set in the image). An Azure Files
  mount would need a storage account key, and the storage account allows Entra ID only. After a
  restart the next run downloads again; content hashes still keep unchanged chunks from being
  re-embedded. A cache that cannot be read or written is logged and skipped, and never fails a
  run.
- **The mock embedding is feature hashing, not semantic.** Local hybrid search is plausible but
  not representative. Ranking quality is measured with real embeddings in the eval set (M7).
