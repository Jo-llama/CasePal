# Prompts

Versioned prompt files, one directory per locale (`de` is primary; `en`, `pl` follow later).
Only files in this directory can become a `TrustedPrompt` (ADR-0002). Prompts must never contain
real client data — not even as examples. Case content is appended as separate sealed parts.
