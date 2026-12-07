# ADR-0019: Document pipeline — encryption, scanning, text-only to the model, raster redaction

Status: accepted (2026-11-24)

## Decision

- **Originals are encrypted before storage** with a random per-document key (AES-256-GCM, bound
  to case and document id). The vault wraps that key with the case key. Opening an original needs
  the vault: allowed for the handling lawyer and the document pipeline only, audited every time.
  Shredding the case key makes every document of the case unreadable.
- **Malware scanning happens on the plaintext, before anything else** (stub with the EICAR
  signature locally, ClamAV via `--profile clamav`). Infected files are deleted, not kept encrypted.
  Because stored originals are ciphertext, Defender for Storage cannot scan them in place; the
  Azure deployment (M9) adds a short-lived quarantine container (CMK-encrypted, lifecycle delete)
  where Defender scans the upload before the pipeline encrypts it.
- **Content decides the type** (PDF, PNG, JPEG by magic bytes), 20 MB, 30 pages.
- **Text extraction**: PDF text layer via pdfium with character boxes; scans via OCR (Tesseract
  `deu` locally and in the worker image, Azure Document Intelligence behind the same interface when
  deployed). Page text is assembled from words, so every character offset maps to a word box.
- **Every page passes the same pseudonymiser** (second scan, fail closed). The pseudonymiser now
  reports the replaced and generalised ranges in input offsets; every word overlapping such a range
  is blacked out. Any page that fails closed stops the whole document (review queue).
- **The model receives pseudonymised page text only**, never images. The redacted copy is for
  people (assistants, the lawyer): pages are rasterised, boxes drawn, embedded pictures (logos,
  letterheads, signatures) blacked out, and written as an image-only PDF without text layer or
  original metadata.
- **Cross-check** (amended by ADR-0025): after processing, the agent reads each page (facts
  recorded with document id and page as source, beside the client's account rather than
  replacing it) and asks the client at most two questions about contradictions.
- **Jobs** run on procrastinate (Postgres) in a separate worker; tests process immediately.

## Consequences / known limits

- On **scans**, logos, stamps, signatures and handwriting are part of the page image and are only
  redacted where OCR recognised text. Assistants viewing redacted scans may therefore see a logo or
  a signature. Until this is addressed (e.g. layout detection, or text-only view for assistants),
  the staff panel (M8) shows assistants the pseudonymised text, and the redacted image only to the
  handling lawyer.
- Over-redaction is accepted (e.g. "250 Mitarbeiter" is boxed completely because it was
  generalised).
