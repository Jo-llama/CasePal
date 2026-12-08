# ADR-0026: Documents are named by their content, never by their file name

Status: accepted (2026-12-07). Extends ADR-0019.

## Context

The client could upload one file at a time, per checklist item, and an upload was shown only by
its status ("verarbeitet"). With five documents that is slow, and the client cannot see which
file is which. Showing the file name is not an option: names such as
`Kuendigung_Mustermann.pdf` carry personal data, and the browser sent them with every upload.

## Decision

- **Many files at once.** The client page has a drop area and a multi-file picker. All files are
  uploaded first, so the worker processes them in parallel; the agent then reads them all and
  answers once (`POST /intake/documents/check`, added 2026-12-08). Documents dropped before the
  client has written anything get a short summary, grouped by document, and a request to tell
  what happened. A file that is too large or unreadable does not stop the others.
- **No file name leaves the browser.** The upload names every file `upload`. The server never
  used the name; now it does not receive it either.
- **A generic name from the content, by code.** The template lists `document_types` (key,
  generic label such as "Abmahnung", a pattern, the checklist item). After processing, the worker
  matches the patterns against the pseudonymised text of the first page with text. Of the types
  that occur, the one occurring first wins (a letter's subject comes before what it mentions
  further down, such as the dismissal warned of at the end of a warning letter). Form-only types
  (an e-mail header) count only if no other type occurs. No match: no name ("Unterlage").
  The model is not asked: the name must not depend on model output, cost nothing, and work
  offline.
- **Filing.** A document uploaded without a checklist item is filed under its type's item. An
  item the client chose stands; the name still says what the document is.
- The name (`document.doc_type`, migration 0011) is shown to the client ("Ihre Unterlagen") and
  in the staff documents tab.

## Consequences

- Rules are config per template; a new case type brings its own document types.
- A pattern can misname a document (an e-mail whose subject is "Kündigung" is named
  "Kündigungsschreiben"). The name is a label for orientation, not a finding: the agent and the
  lawyer still read the content.
- Existing documents keep no name until they are uploaded again.
