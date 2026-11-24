# ADR-0011: Deterministic citation verification

Status: accepted (2026-11-24)

## Decision

After generation, code parses every §/Art. reference, Aktenzeichen and ECLI, resolves it against the index, and checks every quotation as a normalised substring of a retrieved chunk. Unresolved items are marked `unverified` and kept visible.

## Consequences

No hallucinated citation is presented as verified.
