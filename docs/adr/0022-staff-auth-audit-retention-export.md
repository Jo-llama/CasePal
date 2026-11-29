# ADR-0022: Staff authentication, vault-side verification, audit, retention, export API

Status: accepted (2026-11-24)

## Decision

- **Staff sign-in with Microsoft Entra ID.**
  - The staff panel (`apps/staff-web`) uses MSAL: authorization code with PKCE, tokens in
    sessionStorage, and an access token for the CasePal API scope.
  - The API verifies the token: RS256 against the tenant's JWKS, issuer (v1 and v2), audience and
    tenant. It reads the app roles `HandlingLawyer`, `Assistant`, `Admin` and `Export.Read`.
  - MFA is enforced by Conditional Access. An `amr` claim check is available as an option.
  - Locally and in CI, HS256 dev tokens carry the same claims and are refused when deployed.
  - User tokens (`scp`) and app-only tokens (`idtyp=app`) are kept apart. App tokens never reach
    staff routes, and user tokens never reach the export API.
- **The vault verifies the lawyer itself.**
  - The API forwards the user's bearer as `proof` on every staff-side reveal and on opening
    originals or exports.
  - The vault checks the token itself and requires that the case is bound to exactly this lawyer
    (`case_owner`). The binding is made when the lawyer creates the case, needs a valid token, and
    cannot be taken over by another lawyer.
  - A compromised API therefore cannot reveal staff-side real values without a lawyer's token.
  - Client sessions and the document pipeline are still authenticated by the API; the vault's
    endpoint allowlist limits what they can do.
  - Handover (brief §8) means rebinding by the current owner. The data model and audit support it;
    the endpoint is not built yet.
- **Append-only audit (ADR-0013).**
  - Both databases hold an `audit_event` table.
  - Each row is hash-chained to the previous one; `verify` recomputes the chain. Appends are
    serialised (a Postgres advisory lock).
  - A Postgres trigger refuses UPDATE, DELETE and TRUNCATE.
  - Rows are validated to hold only IDs, codes and pseudonyms. A capitalised word without digits,
    i.e. a name, is refused, and token lists must be pseudonyms.
  - App rows are mirrored to the `audit` blob container: one blob per row, WORM retention policy
    in Azure (M9).
  - The vault records reveals, opened originals and exports, owner binding and shredding. The API
    records staff actions, exports, purges and chain checks.
  - Lawyers see the merged log of their case; admins see the global log and run the chain check.
- **Retention (brief §5, §8; ADR-0016).**
  - Closing a case sets `purge_after` (default 183 days, about 6 months; the lawyer may choose
    shorter). Reopening before the purge is possible.
  - Never-submitted intakes are purged after 180 days without activity.
  - The nightly purge works in this order: crypto-shred in the vault (case key, entries, raw
    messages, drafts, owner binding), then delete blobs, then delete every app row of the case.
    If the vault step fails, nothing else is deleted and the next run retries.
  - Only the audit logs remain.
- **Export API for the DMS.**
  - The handling lawyer *releases* a report. The API renders it with real values (vault reveal
    with the lawyer's token) as a ZIP (`report.json`, `report.pdf`, `report.docx`, and
    `manifest.json` with hashes).
  - The ZIP is encrypted with a fresh key; the vault wraps the key under the case key with the
    purpose "export".
  - The DMS integration (app-only token, `Export.Read`) lists, fetches and acknowledges packages.
    The vault verifies the app token before it opens the key.
  - A package is deleted on acknowledgement or after `export_ttl_days` (default 14).
- **Roles.**
  - *HandlingLawyer*: everything for their own cases.
  - *Assistant*: assigned cases, pseudonymised only.
  - *Admin*: configuration overview and audit only, no case endpoints.
  - *Export.Read*: the export API only.

## Consequences / known limits

- The lawyer's delegated token is forwarded to the vault, which accepts the API's audience. In
  Azure (M9) the vault can use on-behalf-of with its own audience instead; the verification code
  stays the same.
- The vault's audit rows are not yet mirrored to blob storage (the vault has no blob access);
  M9 adds that with managed identity.
- Cases created before M8 have no owner binding. They cannot be revealed for staff until they
  are bound (local development data only).
- The shared `packages/ui` from ADR-0007 is not built. The two apps share no code yet; they
  differ in auth (session cookie vs bearer) and layout.
