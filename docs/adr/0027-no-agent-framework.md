# ADR-0027: No agent framework; the intake is steered by code and measured by an eval harness

Status: accepted (2026-12-08). Builds on ADR-0002 (sealed prompt types) and ADR-0011/0012
(deadlines and citations are code).

## Context

In the rehearsals the intake assistant asked about points a document had already answered ("Gab
es Abmahnungen?" with the warning letter uploaded) and mixed up which document said what. Two
remedies came up: an agent framework (LangGraph) to structure the conversation, and GraphRAG to
give the assistant more knowledge.

Both failures were failures of state and steering, not of knowledge: the model did not see which
point a document had covered, and it chose the next question itself. The question space is small
and known in advance (the template's points, about fifteen for a Kündigung).

## Decision

- **No agent framework (LangGraph, LangChain, LlamaIndex).** `tests/architecture` already forbids
  importing them. The privacy boundary lives in the type system: model calls only through
  `casepal_llm.LLMClient`, content only as `TrustedPrompt`, `VerifiedPseudonymisedText`,
  `ModelOutput` or `PublicLegalText`. These frameworks pass prompts as plain strings and would
  route around that boundary. What they offer CasePal has already:

  | Framework feature | CasePal |
  |---|---|
  | State, checkpoints | Facts, messages and requests in Postgres; the state is rebuilt every round |
  | Resume after a failure | Follows from that: a round holds no state of its own |
  | Tool loop | `IntakeAgent._rounds`, tools checked by code |
  | Concurrency | Per-case locks (`CaseLocks`) |
  | Human in the loop | The client confirms the summary, the lawyer reviews the report |

  Their checkpoint stores would also be one more place holding case content that must be
  encrypted, audited and purged on retention.
- **No GraphRAG for the intake.** It retrieves across large unstructured corpora; the intake
  needs a short list of points and what each document says about them. For the legal analysis the
  points of law and their norms are config (`config/legal/issues/`); a graph may be reconsidered
  there if that stops being enough.
- **Steering by code, phrasing by the model.** The state sent each round marks open points that a
  document already covers ("nur bestätigen lassen") and lists the uploaded documents by type; the
  answer after reading documents gets what was read, grouped by document. A question planner
  (`IntakeAgent.plan`, a function of the facts) picks the next open required points in template
  order (the date of receipt first), at most two. Every model round that answers the client ends
  with that directive (`intake_next_points`; `intake_next_none` once none is open or the rounds
  are used up). The model words the questions and puts a document's statement to the client to
  confirm. An answer that recorded nothing gets one silent check round (`intake_record_check`);
  "I don't know" is recorded as `unbekannt` so it is not asked again, but only for the points
  the previous answer was planned to ask (`message.asked`). A later run showed the model closing
  every point a story did not mention as `unbekannt`, which opened the summary after one message;
  the tool now refuses that.
- **Follow-ups are config.** A point of the template can carry `ask_if` (the trigger schema of
  the points of law: `fact`, `pattern`, `unless`). It is required, and planned after the point it
  follows, only once the answers meet it: `betriebsrat_anhoerung` once there is a works council,
  `abfindung_frist` once there is an offer. Code checks the condition, never the model. Where
  the client answered the earlier point, only their answer counts; an answer they did not know
  triggers nothing. Where the client has not spoken to it yet, a document's statement triggers
  it, and the point is put to the client to confirm. Example: an offer whose deadline is only in
  an e-mail; the deadline can end before the deadline for the claim.
- **What a document shows itself is not asked again.** A point can name the document types
  that settle it (`settled_by`). Examples: the dismissal letter settles its form, signer, kind
  and stated grounds; a payslip settles the salary; the warning settles the warning. A fact
  read from an uploaded document of such a type answers the point. The type is found by code
  in the pseudonymised text (`document.doc_type`), never by the model. This narrows ADR-0025
  for these points only. Still put to the client are:
  - what the employer merely asserts (the works council was heard);
  - what a document cannot show (the day the letter arrived, the head count, special
    protection, whether the client has signed an offer).
  Documents first, the client was otherwise asked to confirm about ten points one by one. Live
  (GPT-4.1), documents first went from 9 answers and 11–15 questions to 5 answers and 7
  questions. Still asked: the works council, the offer's deadline, the head count, special
  protection, and the salary that only the contract (not a payslip) stated.
- **The client always gets an answer.** A rejected tool call is answered with the reason
  (`tool_rejected_not_asked` for an "unbekannt" on a point not asked). If a turn has said
  nothing to the client by its last round, that round offers no tools. In one eval run the
  model kept repeating a rejected call until the rounds ran out, and the client got no answer.
- **An eval harness measures the questioning.** `scripts/demo.sh eval`
  (`casepal_api.demo.intake_eval`) plays synthetic client personas against the running local
  stack: one tells the whole story first, one drops all documents before writing anything, one
  opens with a single line and does not know some answers. Each answers from the presenter's
  sheet; after every answer the harness reads the recorded facts through the staff API. The
  report (`.data/intake-eval-report.json`) counts points asked again, points only a document
  covers asked as if nothing were known, when the date of receipt is known, answers with more
  than two points, assessment or advice, "everything is recorded" while required points are
  open, required points the client answered, and whether the run ended with the summary ready or
  stuck. What a question is about is found by keywords (reviewable; `unrecognised` shows where
  they fall short). Prompt and planner changes are judged against it.
- **Baseline (2026-12-08, GPT-4.1):** all three personas end stuck. The model stops asking and
  says everything is recorded while required points are open (it skipped `record_fact` for
  answers given, or never asked); with documents first it recorded a quarter of the required
  points from a detailed opening. The code rightly keeps the summary closed, so the client is left
  with "Ihre Angaben sind vollständig" and nothing to do. This is what the planner has to fix.
- **With the planner (2026-12-08, GPT-4.1):** all three personas reach the summary with every
  required point answered by the client (story first after 5 answers, documents first 8, short
  answers 7). No point was asked again or without its document. Nothing claimed "everything is
  recorded" while points were open, and nothing gave advice. These runs also sharpened the
  harness. A confirmation ("Laut Schreiben … Stimmt das?") belongs to the statement before it.
  Words a question uses in passing ("schriftlich" in the warnings question) are not its point.
- **With follow-ups (2026-12-08, GPT-4.1):** all three personas still reach the summary with
  every required point answered (5, 9 and 7 answers). The hearing of the works council is recorded
  wherever there is one, and not asked where the client does not know of one. The offer's
  deadline is recorded from the story, and with documents first it is confirmed from the e-mail.
  Without follow-ups it was never asked there.

## Consequences

- The agent loop stays a few hundred lines of our own code that the architecture tests can see
  through. Features such as multi-day workflows with approvals would need their own design (the
  job queue and tables first) rather than a framework.
- A new follow-up is a template change (`ask_if`), reviewed like the points of law, plus an
  entry in the demo script (`also`) and the harness topics.
- Whether the planner asks better than the model alone is decided by the eval report, not by
  opinion.
