# ADR-0024: Statute versions on the Stichtag

Status: proposed (2026-12-07), needs a decision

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

## Proposal

Option 2, plus the live check from option 3:

- Option 2 gives correct texts for every Stichtag after its rollout, at the cost of one schema
  change. The report keeps the flag for older Stichtage.
- The NeuRIS check costs one request per law per night. It tells us when option 3 becomes
  possible, and that option would then fill the history backwards.

Not decided here: how long superseded versions are kept. The longest limitation periods in
labour law suggest at least 4 years after `valid_to`.

## Consequences if accepted

- The index stores `valid_from` and `valid_to` per chunk. Retrieval takes the Stichtag, so
  `Retriever.case_sources` gets a date argument.
- The citation check (ADR-0011) resolves a § reference against the version used in the
  analysis, not the current one.
- The report names the version it cites ("in der Fassung vom …").
