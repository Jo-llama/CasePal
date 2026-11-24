#!/usr/bin/env bash
# Entra ID app registrations for one CasePal environment (ADR-0022, ADR-0023). Idempotent.
# Run once per environment by a tenant administrator:
#
#   infra/entra/setup-app-registrations.sh <env> <staff-host>
#   e.g. infra/entra/setup-app-registrations.sh prod kanzlei-staff.example.de
#
# Creates:
#   CasePal API (<env>)          api://casepal-<env>; app roles HandlingLawyer, Assistant, Admin
#                                (users) and Export.Read (applications); scope casepal.access
#   CasePal Staff (<env>)        SPA, redirect https://<staff-host>/login, delegated casepal.access
#   CasePal Vault (<env>)        api://casepal-vault-<env>; app role Service.Call
#   CasePal Pseudonymizer (<env>) api://casepal-pseudonymizer-<env>; app role Service.Call
#   CasePal DMS Export (<env>)   client of the API with Export.Read (credential: federated or
#                                certificate, created by the firm's IT — never a secret here)
# Prints the values for the GitHub environment variables at the end.
set -euo pipefail

ENV="${1:?env (dev|staging|prod)}"
STAFF_HOST="${2:?staff host name}"
TENANT_ID="$(az account show --query tenantId -o tsv)"

app_id() { az ad app list --filter "displayName eq '$1'" --query "[0].appId" -o tsv; }
object_id() { az ad app show --id "$1" --query id -o tsv; }
ensure_sp() { az ad sp show --id "$1" >/dev/null 2>&1 || az ad sp create --id "$1" >/dev/null; }
uuid() { python3 -c 'import uuid; print(uuid.uuid4())'; }

ensure_app() { # name, identifier uri → appId
  local name="$1" uri="$2" id
  id="$(app_id "$name")"
  if [[ -z "$id" ]]; then
    id="$(az ad app create --display-name "$name" --sign-in-audience AzureADMyOrg --query appId -o tsv)"
  fi
  az ad app update --id "$id" --identifier-uris "$uri"
  # v2 access tokens (issuer login.microsoftonline.com/<tenant>/v2.0)
  az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$(object_id "$id")" \
    --body '{"api": {"requestedAccessTokenVersion": 2}}' >/dev/null
  ensure_sp "$id"
  echo "$id"
}

set_roles() { # appId, roles json (array) — keeps existing role ids stable
  local id="$1" roles="$2" obj
  obj="$(object_id "$id")"
  existing="$(az ad app show --id "$id" --query appRoles -o json)"
  merged="$(python3 - "$existing" "$roles" <<'PY'
import json, sys, uuid
existing = {r["value"]: r for r in json.loads(sys.argv[1])}
out = []
for role in json.loads(sys.argv[2]):
    current = existing.get(role["value"])
    role["id"] = current["id"] if current else str(uuid.uuid4())
    role["isEnabled"] = True
    out.append(role)
print(json.dumps({"appRoles": out}))
PY
)"
  az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$obj" --body "$merged" >/dev/null
}

# ---- API ------------------------------------------------------------------------------------
API_ID="$(ensure_app "CasePal API ($ENV)" "api://casepal-$ENV")"
set_roles "$API_ID" '[
  {"value": "HandlingLawyer", "displayName": "Handling lawyer", "description": "Own cases, real data, originals, links", "allowedMemberTypes": ["User"]},
  {"value": "Assistant", "displayName": "Assistant", "description": "Assigned cases, pseudonymised data only", "allowedMemberTypes": ["User"]},
  {"value": "Admin", "displayName": "Admin", "description": "Configuration and audit only, no case content", "allowedMemberTypes": ["User"]},
  {"value": "Export.Read", "displayName": "Export.Read", "description": "DMS integration: released export packages", "allowedMemberTypes": ["Application"]}
]'
API_OBJ="$(object_id "$API_ID")"
SCOPE_ID="$(az ad app show --id "$API_ID" --query "api.oauth2PermissionScopes[?value=='casepal.access'].id | [0]" -o tsv)"
[[ -n "$SCOPE_ID" ]] || SCOPE_ID="$(uuid)"
az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$API_OBJ" --body "{
  \"api\": {\"requestedAccessTokenVersion\": 2, \"oauth2PermissionScopes\": [{
    \"id\": \"$SCOPE_ID\", \"value\": \"casepal.access\", \"type\": \"User\", \"isEnabled\": true,
    \"adminConsentDisplayName\": \"Access CasePal\", \"adminConsentDescription\": \"Use the CasePal staff panel\"}]}
}" >/dev/null
# Users must be assigned an app role to sign in at all.
az ad sp update --id "$API_ID" --set appRoleAssignmentRequired=true

# ---- Staff panel (SPA, PKCE) ----------------------------------------------------------------
STAFF_ID="$(app_id "CasePal Staff ($ENV)")"
if [[ -z "$STAFF_ID" ]]; then
  STAFF_ID="$(az ad app create --display-name "CasePal Staff ($ENV)" --sign-in-audience AzureADMyOrg --query appId -o tsv)"
fi
az rest --method PATCH --uri "https://graph.microsoft.com/v1.0/applications/$(object_id "$STAFF_ID")" --body "{
  \"spa\": {\"redirectUris\": [\"https://$STAFF_HOST/login\"]},
  \"requiredResourceAccess\": [{\"resourceAppId\": \"$API_ID\", \"resourceAccess\": [{\"id\": \"$SCOPE_ID\", \"type\": \"Scope\"}]}]
}" >/dev/null
ensure_sp "$STAFF_ID"
az ad app permission admin-consent --id "$STAFF_ID" || echo "admin consent: grant in the portal"

# ---- Internal service audiences --------------------------------------------------------------
VAULT_ID="$(ensure_app "CasePal Vault ($ENV)" "api://casepal-vault-$ENV")"
PSEUDO_ID="$(ensure_app "CasePal Pseudonymizer ($ENV)" "api://casepal-pseudonymizer-$ENV")"
for id in "$VAULT_ID" "$PSEUDO_ID"; do
  set_roles "$id" '[{"value": "Service.Call", "displayName": "Service.Call", "description": "CasePal service identity", "allowedMemberTypes": ["Application"]}]'
  az ad sp update --id "$id" --set appRoleAssignmentRequired=true
done

# ---- DMS integration (client credentials, Export.Read) ----------------------------------------
DMS_ID="$(app_id "CasePal DMS Export ($ENV)")"
if [[ -z "$DMS_ID" ]]; then
  DMS_ID="$(az ad app create --display-name "CasePal DMS Export ($ENV)" --sign-in-audience AzureADMyOrg --query appId -o tsv)"
fi
ensure_sp "$DMS_ID"
EXPORT_ROLE="$(az ad app show --id "$API_ID" --query "appRoles[?value=='Export.Read'].id | [0]" -o tsv)"
DMS_SP="$(az ad sp show --id "$DMS_ID" --query id -o tsv)"
API_SP="$(az ad sp show --id "$API_ID" --query id -o tsv)"
if ! az rest --method GET --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$DMS_SP/appRoleAssignments" \
    --query "value[?appRoleId=='$EXPORT_ROLE']" -o tsv | grep -q .; then
  az rest --method POST --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$DMS_SP/appRoleAssignments" \
    --body "{\"principalId\": \"$DMS_SP\", \"resourceId\": \"$API_SP\", \"appRoleId\": \"$EXPORT_ROLE\"}" >/dev/null
fi

cat <<EOF

GitHub environment "$ENV" — variables:
  AZURE_TENANT_ID=$TENANT_ID
  ENTRA_API_AUDIENCE=api://casepal-$ENV,$API_ID
  ENTRA_VAULT_AUDIENCE=api://casepal-vault-$ENV
  ENTRA_PSEUDONYMIZER_AUDIENCE=api://casepal-pseudonymizer-$ENV
  ENTRA_VAULT_APP_ID=$VAULT_ID
  ENTRA_PSEUDONYMIZER_APP_ID=$PSEUDO_ID
  NEXT_PUBLIC_ENTRA_CLIENT_ID=$STAFF_ID
  NEXT_PUBLIC_ENTRA_API_SCOPE=api://casepal-$ENV/casepal.access
Next: assign users to the app roles of "CasePal API ($ENV)"; require MFA for it with a
Conditional Access policy; after the first deployment run infra/entra/assign-service-roles.sh.
EOF
