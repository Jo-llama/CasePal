# ADR-0006: Config-driven generalisation preserving legal thresholds

Status: accepted (2026-11-24)

## Decision

`config/generalisation.yaml` defines how quasi-identifiers are coarsened: head count into buckets whose boundaries match § 23 KSchG, BetrVG and § 17 KSchG thresholds; industry to a broad sector; location to Bundesland; date of birth to age. Dates, deadlines, amounts and durations are kept. Employer identity (name, group, brands, web/email domains, addresses, managers, HR contacts) is pseudonymised like personal data.

## Consequences

Legal analysis keeps every fact it needs; re-identification by combination is harder.
