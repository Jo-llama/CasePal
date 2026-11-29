#!/usr/bin/env bash
# After a deployment: allow the managed identities to obtain tokens for the internal services
# (ADR-0023). Idempotent. The vault and the pseudonymiser additionally check the caller's
# object id against their allowlist (CASEPAL_VAULT_CALLERS / CASEPAL_PSEUDO_CALLERS).
#
#   infra/entra/assign-service-roles.sh <env> <resource-group>
set -euo pipefail

ENV="${1:?env}"
RG="${2:?resource group}"

identity() { az identity list -g "$RG" --query "[?ends_with(name, '-$1')].principalId | [0]" -o tsv; }
sp_of() { az ad sp list --filter "displayName eq '$1'" --query "[0].id" -o tsv; }
role_of() { az ad sp show --id "$1" --query "appRoles[?value=='Service.Call'].id | [0]" -o tsv; }

assign() { # principal object id, resource sp id
  local principal="$1" resource="$2" role
  role="$(role_of "$resource")"
  if ! az rest --method GET --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$principal/appRoleAssignments" \
      --query "value[?resourceId=='$resource' && appRoleId=='$role']" -o tsv | grep -q .; then
    az rest --method POST --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$principal/appRoleAssignments" \
      --body "{\"principalId\": \"$principal\", \"resourceId\": \"$resource\", \"appRoleId\": \"$role\"}" >/dev/null
  fi
}

VAULT_SP="$(sp_of "CasePal Vault ($ENV)")"
PSEUDO_SP="$(sp_of "CasePal Pseudonymizer ($ENV)")"
API="$(identity api)"
WORKER="$(identity worker)"
PSEUDO="$(identity pseudonymizer)"

for principal in "$API" "$WORKER" "$PSEUDO"; do assign "$principal" "$VAULT_SP"; done
for principal in "$API" "$WORKER"; do assign "$principal" "$PSEUDO_SP"; done
echo "service roles assigned"
