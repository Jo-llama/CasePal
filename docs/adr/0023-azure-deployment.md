# ADR-0023: Azure deployment — Bicep, managed identities, private networking

Status: accepted (2026-11-24)

## Decision

- **One resource group per firm and environment, Germany West Central, defined in Bicep.**
  `infra/bicep/main.bicep` with modules; parameters come from `env/<env>.bicepparam` and the
  GitHub environment variables, so no tenant-specific data is in the repository. CI compiles and
  lints the templates on every pull request.
- **Private by default.**
  - Postgres, Storage, Key Vault, OpenAI, Language, Document Intelligence, AI Search and ACR are
    reached through private endpoints or VNet integration; public network access is disabled.
  - The Container Apps environment has no public access either. Front Door Premium with WAF
    reaches only the two web apps and the export route (`/export/v1/*` of the api) over private
    link.
  - The api, vault and pseudonymiser are otherwise reachable only inside the environment.
    Traffic between apps is encrypted by the environment (peer-traffic encryption).
- **WAF.** Microsoft Default Rule Set 2.1 and the Bot Manager rule set in prevention mode. A rate
  limit per client IP on the one-time-code endpoints adds to the per-invitation lockout in the
  api. An optional IP allowlist covers the staff panel and the export API.
- **No keys anywhere.**
  - Each service has a user-assigned managed identity with only the roles it needs: blob data, the
    quarantine container's tags, OpenAI user, Language, Document Intelligence, search reader or
    contributor, ACS, the Key Vault KEK (vault only), and the audit container (vault only).
  - Local authentication is disabled on every AI and storage resource; Postgres has password
    authentication disabled and uses Entra tokens (`casepal_core.service_auth`).
  - Calls between services carry Entra app-only tokens for the callee's app registration. The
    callee identifies the caller by its object ID and applies the existing per-caller endpoint
    allowlist (`EntraCallers`).
  - The worker runs the api code and is allowlisted under the api's caller name.
  - The three generated secrets (receipt key, OTP key, blind-index key) live in Key Vault. They
    are created once by the workflow through the ARM control plane, because the vault's data
    plane is private, and are read by the containers through Key Vault references.
- **Customer-managed keys.** Storage and Postgres are encrypted with HSM-backed keys in Key Vault
  Premium, with purge protection and automatic rotation. The vault's KEK is in the same Key Vault
  and only the vault identity may use it.
- **Defender for Storage** scans uploads on arrival.
  - Because originals are stored encrypted, the worker first places the plaintext into the
    private `quarantine` container and waits for the blob index tag
    "Malware Scanning scan result". It deletes the blob right after the verdict; a lifecycle rule
    deletes anything left after one day.
  - No verdict within 180 s fails closed.
- **Azure services behind the existing interfaces.** OCR is Document Intelligence `prebuilt-read`
  (word boxes, lines from text spans). One-time codes are sent through Azure Communication
  Services, e-mail and SMS, data location Germany, with the code only. Legal search uses Azure AI
  Search (ADR-0020), and the model is Azure OpenAI, Data Zone EU.
- **The audit is mirrored WORM.** App and vault audit rows are copied to the `audit` container,
  which has a time-based immutability policy. The policy is created unlocked and is locked
  manually after the first production check (irreversible).
- **Scale-out.** Agent turns of one case are serialised across api replicas with a Postgres
  session advisory lock (`PostgresCaseLocks`).
- **Strict CSP.** Both web apps set a per-request nonce in `src/proxy.ts` and render every page
  per request (no prerendered shell, no `cacheComponents`), so scripts run only with the nonce:
  `strict-dynamic`, and no `unsafe-inline` for scripts.
- **Pipeline** (`.github/workflows/deploy.yml`, OIDC):
  1. base infrastructure without apps, then the secret bootstrap;
  2. images, one per service, tagged with the commit SHA;
  3. the full deployment;
  4. the `casepal-db-roles` job (Entra roles for the identities; separate databases, ADR-0004),
     then the vault and app migrations;
  5. approval of Front Door's private-link connections and the service-role assignment;
  6. smoke tests (CSP nonce present, staff and export APIs refuse calls without a token).
  dev deploys on every push to main; staging and prod need the GitHub environment's approval.

## Consequences / known limits

- **App registrations are Graph objects, not ARM resources.** They are created by
  `infra/entra/setup-app-registrations.sh`, run once by a tenant administrator. Conditional
  Access (MFA) and user-role assignment are tenant administration and are documented in the
  runbook.
- **Not deployed or tested against a live subscription in this repository.** The templates
  compile and lint, and the code paths are covered by tests with fakes. The first real deployment
  must follow `docs/deployment.md` and check the items marked "verify".
- **The app role owns its tables**, so it could disable the audit trigger. Tampering would still
  break the hash chain, and the WORM mirror keeps the original rows.
- **Some services need preview API versions:** the Container Apps environment (for
  `publicNetworkAccess`) and the Defender for Storage settings.
