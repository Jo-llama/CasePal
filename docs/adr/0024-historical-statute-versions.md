# ADR-0024: Statute versions on the Stichtag

Status: accepted (2026-12-07)

## Context

A case is judged by the law in force on its Stichtag (for a Kündigung: when it was received). The
index holds only the current version of each statute (ADR-0020). Since ADR-0021 was amended on
2026-12-06, the report flags laws whose Stand is after the Stichtag or less than 24 months before
it, and the lawyer checks the old text by hand. A flag means "may differ", not "this paragraph
changed".

What the sources offer (checked 2026-12-07):

- **Gesetze im Internet:** current version only. The Stand line names the last amending act, not
  which paragraphs it changed.
- **NeuRIS (test phase):** the ELI scheme carries a point in time
  (`eli/bund/bgbl-1/1951/s499/2021-06-14/1/deu`), and `/v1/legislation` accepts
  `temporalCoverageFrom/To` and `mostRelevantOn`. In practice, a query for KSchG over 2010–2026
  returns one version, the current one (in force since 2021-06-14). BGB is not found by its
  abbreviation. `/v1/legislation/changelog` lists changes over time.
- **Commercial or private collections** (for example buzer.de, dejure.org) show old versions,
  but their terms do not allow automated reuse. Not considered further.

So no source can give us an older official text today.

## Options

1. **Keep the flag only (status quo).** No index change. The lawyer looks up the old version in
   every flagged case. This is cheap, but the analysis prompt still gets the current text,
   and the model may reason from it.
2. **Keep versions from now on.** When an ingest sees a new Stand for a law, the chunks of the
   previous version stay in the index, marked with `valid_from` and `valid_to`, instead of being
   replaced.
   - Chunk ids include the version date.
   - Retrieval for a case filters to the version valid on the Stichtag and falls back to the
     current one with the flag.
   - The history only starts with the first run after the change, so cases whose Stichtag is
     earlier still rely on the flag.
   - Needs an index schema change in all three backends (memory, pgvector, Azure AI Search),
     a migration, and contract tests.
3. **Fetch old versions from NeuRIS once it serves them.** The point-in-time ELI and the
   coverage filters already exist. A small live check could watch for more than one version of
   a configured law and report when NeuRIS starts to return history. Building the adapter now
   would target an API that does not return the data yet.

## Decision

Option 2, plus the live check from option 3. Option 2 gives correct texts for every Stichtag
after its rollout, at the cost of one schema change; the report keeps the flag for older
Stichtage. The live check tells us when option 3 becomes possible, which would fill the history
backwards.

- **Validity per chunk:** `valid_from` and `valid_to` (`IndexedChunk`; Postgres migration
  `0010_legal_versions`; two filterable fields in Azure AI Search, added to the existing index by
  `ensure`). Empty means open: the current version has no `valid_to`, the oldest stored one no
  `valid_from`. Every row indexed before this change is therefore "the only version, valid for
  every date", which is what we know; no backfill is needed.
- **Ingest** (`Ingestor._keep_previous_version`): when a law arrives with a later Stand than the
  stored one, the stored chunks are copied to the document key `gii:<law>@<old Stand>` with
  `valid_to` = the new Stand, and the new chunks start there (`valid_from`). A text change
  under the same Stand (a correction) replaces in place; a Stand that moves backwards is
  treated as a source glitch and replaces in place too. Run stats count `chunks_archived`.
- **Choosing a version:** `SearchFilters.in_force_on` and `SearchIndex.norm(..., on=)` select
  the chunk with `valid_from <= date < valid_to`; exactly one version of a law matches. Without
  a date, only current versions are returned, so nothing that does not ask sees old texts.
  Decisions have no versions and always match.
- **Analysis** (ADR-0021): statutes are retrieved, and § references checked (ADR-0011), in the
  version in force on the Stichtag. A superseded version is labelled "Fassung bis <date>" in the
  report and the staff view. The Fassung check still runs on the version used: the Stand of an
  amending law is not the day it took effect, so "kurz vor dem Stichtag" stays a flag, and a
  Stichtag older than the stored history falls back to the oldest version with its flag.
- **Live check:** `test_neuris_serves_no_statute_history_yet` (nightly, `-m live`) fails when
  NeuRIS returns more than one KSchG version for 2010 to today.

## Consequences / known limits

- **History starts with the first new Stand after the rollout.** Cases with an earlier Stichtag
  keep relying on the flag and the lawyer's check.
- **The version boundary is the Stand date** (date of the amending law), not the day the
  amendment took effect, which may be later. Between the two, the report may cite the newer
  text; the "kurz vor dem Stichtag" flag covers that window.
- **Superseded versions are kept without a time limit for now.** They are public texts, a few
  thousand chunks per amended law at most. A retention rule (at least 4 years after `valid_to`,
  the longest limitation periods in labour law) can follow when the index grows.
- **Each archived version is embedded again** (new chunk ids). That happens once per amendment.
