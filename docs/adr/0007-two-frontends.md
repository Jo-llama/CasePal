# ADR-0007: Two frontends on separate hostnames

Status: accepted (2026-11-24)

## Decision

`apps/intake-web` (public, token + OTP) and `apps/staff-web` (Entra ID only) are separate Next.js apps sharing `packages/ui` and `packages/i18n`.

## Consequences

The staff panel can be restricted at Front Door independently; a bug in one app cannot expose the other's routes.
