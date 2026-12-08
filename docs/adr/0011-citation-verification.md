# ADR-0011: Deterministic citation verification

Status: accepted (2026-11-24)

## Decision

After generation, code parses every §/Art. reference, Aktenzeichen and ECLI, resolves it against the index, and checks every quotation as a normalised substring of a retrieved chunk. Unresolved items are marked `unverified` and kept visible.

## Consequences

No hallucinated citation is presented as verified.

## Decisions the model names from memory (2026-12-09)

An Aktenzeichen or ECLI that is not in the index was not among the sources the model was given: it comes from the model's memory and may be real, misremembered or invented. The prompt forbids such citations; where the model names one anyway, code takes it out of the Gutachten (with court, date and Rn.; a visible marker where it stood in running text) and lists it apart as “vom Modell zusätzlich genannt, ungeprüft”, in the report, the exports and the gaps. Norms and quotations that fail the check stay in the text, marked `unverified`, because their parsing can misfire and the text around them depends on them.

## Konfidenz capped by code (2026-12-09)

The model rates each issue hoch / mittel / niedrig; the rating is uncalibrated and blind to this check. Code caps it at mittel when a citation stays unverified, a decision without a source was removed, or a fact the issue rests on (`facts` in the issue catalogue, plus trigger and tenure facts) is missing, unknown or only presumed. The report keeps the model's rating and the reasons, and shows them where the rating was lowered.
