# ADR-0025: A document's statements stand beside the client's account

Status: accepted (2026-12-07). Amends the cross-check in ADR-0019.

## Context

In the interview rehearsal (2026-12-07) the client said the works council was told only days
before the dismissal and never answered. The dismissal letter says, as such letters usually do,
that the works council was "ordnungsgemäß angehört". Reading the letter, the agent recorded that
sentence as the `betriebsrat` fact with certainty `sicher`, which replaced the client's account
(a new fact superseded every earlier fact of its key). The report then examined no works-council
point at all, although that was the case's strongest one. In the same run the agent answered "habe
ich erfasst" to the client's works-council answer without calling `record_fact`, so the client's
account had never been stored in the first place.

## Decision

- **Supersession stays on one side.** A fact from the client (a message or a correction) replaces
  only the client's earlier facts of that key; a fact from a document replaces only that
  document's earlier reading. Neither side replaces the other, and both stay current.
- **The source travels with the fact.** The agent's state and the analysis prompt show each fact
  as `key | certainty | source | value`, with source `Person`, `Person (Korrektur)` or
  `Unterlage` (trusted labels registered in code). The document-check prompt asks for the
  document's statement as such ("Laut …: …"), not for the sender's assessments as findings.
- **Only the client answers a point.** A required point counts as answered (open points, summary
  ready) only with a fact from the client. A document's statement alone leaves it open, so the
  client is still asked.
- **The Tatbestand lists a document's statements apart** ("Laut Unterlagen"), next to the
  client's account, which is classified as before. Code does not judge whether two wordings
  contradict: in the second rehearsal run, comparing values marked almost every point disputed,
  because a letter and a client never word the same fact alike. Contradictions surface where they
  can be judged: the agent notes them ("Abweichung: …") and asks the client, and the assessment
  sees both statements with their source. The client's summary labels a document's statement
  ("laut Ihrer Unterlage").
- **A claimed note gets recorded.** If a turn's visible reply says something was noted
  (festgehalten, notiert, erfasst, …) and no fact was recorded in that turn, the agent runs one
  silent round with a trusted reminder prompt. Its output is neither shown nor stored; only its
  tool calls take effect. The mock's default reply no longer claims a note.

## Consequences

- A key can hold two current facts. Consumers that assumed one per key (summary, Tatbestand,
  issue triggers) already handle lists; reports gain a "laut_unterlagen" list (older reports have
  none and render as before); the issue triggers now also fire on a document's statement
  about the works council.
- The reminder round adds one model call, only on turns where the model claims a note it did not
  make. The check is a word list on the model's visible text; a reply that records nothing and
  claims nothing is not caught. That is accepted: such a reply asks a question rather than
  confirming one.
