# Deploying CasePal to Azure — runbook

For the firm's IT administrator. Covers one environment (`dev`, `staging` or `prod`). The
architecture is described in ADR-0014, ADR-0022 and ADR-0023.

## 1. Prerequisites (once per tenant)

1. **Subscription and region.** Use an Azure subscription for the firm, region Germany West
   Central. Request quota for Azure OpenAI with *Data Zone Standard* deployments in the EU data
   zone for the chosen chat model and `text-embedding-3-small`.
2. **Resource group** per environment, e.g. `rg-casepal-prod` (the workflow creates it).
3. **Deployment identity (GitHub OIDC).**
   - Create an app registration, e.g. "CasePal Deploy (prod)", with a federated credential for
     `repo:<org>/<repo>:environment:prod`.
   - Give it these roles on the resource group: *Contributor*, *User Access Administrator* (the
     templates create role assignments) and *Key Vault Secrets Officer* (secret bootstrap).
   - It also needs Graph permission *Application.ReadWrite.OwnedBy* for the service-role
     assignment step, or run `infra/entra/assign-service-roles.sh` by hand.
4. **Postgres administrators.** Create an Entra group, e.g. "CasePal DB Admins (prod)", that
   contains the deployment identity. The managed identity `…-dbadmin` is added as a second
   administrator by the templates.
5. **App registrations.** As a tenant administrator, run:

   ```bash
   infra/entra/setup-app-registrations.sh prod <staff host name>
   ```

   The script prints the values for the GitHub environment variables. The staff host is the
   Front Door staff endpoint, or the custom domain you will add in step 5.
6. **Users and MFA.**
   - Assign lawyers, assistants and admins to the app roles of "CasePal API (prod)" (Enterprise
     applications → Users and groups).
   - Create a Conditional Access policy that requires MFA for "CasePal API (prod)" and
     "CasePal Staff (prod)".
7. **DMS integration.** The firm's DMS signs in as "CasePal DMS Export (prod)" with a certificate
   or a federated credential created by IT. It has the app role `Export.Read`.

## 2. GitHub environment

In *Settings → Environments → prod*:

- Add a required reviewer.
- Set the variables listed at the top of `.github/workflows/deploy.yml`:
  - the IDs printed by the Entra script;
  - `CASEPAL_PREFIX`;
  - the Postgres admin group ID and name;
  - `EMAIL_DOMAIN`: a verified domain in Azure Communication Services, for e-mail;
  - `SMS_SENDER`: a number or alphanumeric sender registered in ACS, for SMS;
  - optionally `STAFF_ALLOWED_IPS` (comma-separated CIDRs) to restrict the staff panel and the
    export API to the firm's network.

Pushes to `main` deploy to dev only after you set the **repository** variable
`DEPLOY_ENABLED=true`. Set it once dev deploys successfully by hand; manual runs always work.

## 3. First deployment

Run *Actions → deploy → Run workflow → prod*. The workflow:

1. deploys the infrastructure without apps (`deployApps=false`) and creates the three secrets in
   Key Vault once;
2. builds and pushes the six images, tagged with the commit SHA;
3. deploys the apps and jobs;
4. runs `casepal-db-roles`, then `casepal-migrate-vault` and `casepal-migrate-app`;
5. approves Front Door's private-link connections and lets the service identities call the vault
   and the pseudonymiser;
6. runs the smoke tests.

**Verify on the first deployment:**

- [ ] Defender for Storage: upload the EICAR test file through the intake. The document must be
      marked as infected and deleted.
- [ ] Code delivery: an e-mail and an SMS with the code arrive, and nothing else is in them.
- [ ] Staff sign-in with MFA works; assistants never see real names, and the `/admin` page shows
      both audit chains as intact.
- [ ] `az storage blob list --container-name audit --auth-mode login` shows mirrored rows from
      `app/` and `vault/`.
- [ ] The nightly workflows `nightly-azure-pii` and `nightly-legal-sources` are configured
      (repository variables) and green; `eval` has run with the real model.
- [ ] Log Analytics: application logs contain IDs and pseudonyms only (spot-check).

## 4. After verification (production)

- **Lock the WORM policy** of the `audit` container. This is irreversible:
  `az storage container immutability-policy lock …`
- Add custom domains for intake and staff in Front Door, with managed certificates. Then update
  the SPA redirect URI (re-run the Entra script with the new host).
- The legal ingestion runs nightly in the worker. Check the first run in the worker's console
  (`python -m casepal_legal stats`). The Azure AI Search index `casepal-legal` is created on the
  first run.

## 5. Operations

- **Deploy:** run the workflow (dev deploys on every push to main). Migrations run before the new
  revision takes traffic.
- **Rollback:** redeploy the previous commit SHA (*Run workflow* on that commit). Database
  migrations are forward-only in production; write a new migration instead of downgrading.
- **Key rotation:**
  - The storage and Postgres CMKs rotate automatically (policy: 2 years). The vault KEK can be
    rotated in Key Vault; existing case keys stay unwrappable with older key versions.
  - Rotating the receipt key invalidates stored receipts. Doing it requires a planned
    re-pseudonymisation and is not part of normal operations.
- **Retention:** the worker purges closed cases after `CASEPAL_RETENTION_DAYS` (default 183) and
  stale intakes after 180 days. Only the audit log remains.
- **Incidents:**
  - To revoke access, remove the user's app role assignment.
  - To stop intake, disable the intake endpoint in Front Door.
  - All reveals of real names are in the vault's audit chain (`/admin` → Protokoll).
