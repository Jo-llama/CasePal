# ADR-0004: Vault as separate database and service

Status: accepted (2026-11-24)

## Decision

A separate Postgres database with its own role, reachable only by `services/vault`. Per-case DEK (AES-256-GCM) wrapped by a Key Vault key (local key file in dev). Mapping lookups use an HMAC blind index over normalised surface forms, so matching never needs decryption. Retention deletes the DEK (crypto-shredding).

## Consequences

Real values exist in exactly one store. Deleting a case is one key deletion plus blob cleanup.
