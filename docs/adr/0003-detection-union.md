# ADR-0003: Detection as a union of detectors, fail closed

Status: accepted (2026-11-24)

## Decision

Detectors: (1) dictionary matching of structured-capture values via the vault blind index, (2) Presidio with `de_core_news_lg` and custom German recognisers, (3) Azure AI Language PII behind a `Detector` interface. The union of hits is replaced. A second scan runs on the result, ignoring pseudonym tokens and an explicit allowlist of kept types (dates, amounts, durations, norms). Any residual hit, or any required detector being unavailable, fails closed: no LLM call, neutral client message, `review_item`.

Azure AI Language PII is required in every deployed environment. In CI a replay detector serves recorded Azure responses for the synthetic corpus; a nightly workflow runs the corpus against the real endpoint and fails on drift. The fail-closed path is tested by making the replay detector report itself unavailable. Sending raw data to Azure AI Language and Document Intelligence (Germany West Central) is accepted by the firm.

## Consequences

False positives create review work; the block rate is measured in the leak suite.
