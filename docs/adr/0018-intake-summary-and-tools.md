# ADR-0018: Deterministic summary, template-sourced explanations, two tools only

Status: accepted (2026-11-24)

## Decision

- **Exactly two tools.** Legal questions of the client are recorded with `record_fact` under the
  reserved key `rechtsfrage_mandant`; anything that fits no template key goes to `sonstiges`.
  Both keys exist in every template. Unknown tools, keys, certainties or non-string arguments are
  rejected and never executed; the model receives "abgelehnt".
- **Explanations come from the template.** `request_document` takes only a checklist key; the text
  the client sees ("why we need this") is the template's `reason`, not model output.
- **The summary is built from recorded facts, not written by the model.** Each template point shows
  the current value(s), certainty and whether the client corrected it. The client corrects in their
  own words; corrections pass through the same gate (pseudonymisation, second scan, fail closed).
- **Confirmation is bound to what was shown.** The client confirms a list of fact ids; if facts
  changed meanwhile, the API answers 409 and the summary is shown again. Confirmation is the single
  submission.
- **Client text cannot escape the data block.** The pseudonymiser neutralises `[` `]` and `<` `>`
  in client text, so it can neither forge a pseudonym token nor close `<daten>`.

## Consequences

No model-written text reaches the lawyer as "the client's confirmed account" without the client
having seen and confirmed each point. Model replies to the client can still contain unwanted advice;
this is covered by the system prompt and will be measured by the eval suite (M7).
