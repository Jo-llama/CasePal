// Managed identities and Key Vault (premium, HSM keys, purge protection, RBAC, private).
param prefix string
param location string
param subnetId string
param keyVaultZoneId string
param tenantId string = subscription().tenantId
param tags object = {}

// dbadmin: Postgres Entra administrator used only by the casepal-db-roles job
var services = ['api', 'worker', 'vault', 'pseudonymizer', 'web', 'cmk', 'dbadmin']

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for s in services: {
  name: '${prefix}-${s}'
  location: location
  tags: tags
}]

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: take('${replace(prefix, '-', '')}kv${uniqueString(resourceGroup().id)}', 24)
  location: location
  tags: tags
  properties: {
    tenantId: tenantId
    sku: { family: 'A', name: 'premium' }
    enableRbacAuthorization: true
    enablePurgeProtection: true
    softDeleteRetentionInDays: 90
    publicNetworkAccess: 'Disabled'
    networkAcls: { defaultAction: 'Deny', bypass: 'AzureServices' }
  }
}

// HSM-backed keys: storage and Postgres encryption (CMK) and the vault's KEK (ADR-0004).
resource keys 'Microsoft.KeyVault/vaults/keys@2023-07-01' = [for k in ['cmk-storage', 'cmk-postgres', 'vault-kek']: {
  parent: kv
  name: k
  properties: {
    kty: 'RSA-HSM'
    keySize: 3072
    keyOps: ['wrapKey', 'unwrapKey']
    rotationPolicy: {
      attributes: { expiryTime: 'P2Y' }
      lifetimeActions: [{ action: { type: 'rotate' }, trigger: { timeBeforeExpiry: 'P60D' } }]
    }
  }
}]

module pe 'private-endpoint.bicep' = {
  name: '${prefix}-kv-pe'
  params: {
    name: '${prefix}-kv-pe'
    location: location
    subnetId: subnetId
    resourceId: kv.id
    groupId: 'vault'
    zoneId: keyVaultZoneId
    tags: tags
  }
}

var cryptoServiceEncryptionUser = 'e147488a-f6f5-4113-8e2d-b22465e65bf6'
var cryptoUser = '12338af0-0e69-4776-bea7-57ae8d297424'
var secretsUser = '4633458b-17de-408a-b874-0445c86b69e6'

// CMK identity may wrap/unwrap with the storage and Postgres keys.
resource cmkRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for i in [0, 1]: {
  scope: keys[i]
  name: guid(keys[i].id, identities[5].id, cryptoServiceEncryptionUser)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cryptoServiceEncryptionUser)
    principalId: identities[5].properties.principalId
    principalType: 'ServicePrincipal'
  }
}]

// Only the vault service may use the KEK.
resource kekRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: keys[2]
  name: guid(keys[2].id, identities[2].id, cryptoUser)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cryptoUser)
    principalId: identities[2].properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// Secrets (receipt key, OTP key, blind-index key) are read by the services that need them.
resource secretRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for i in [0, 1, 2, 3]: {
  scope: kv
  name: guid(kv.id, identities[i].id, secretsUser)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', secretsUser)
    principalId: identities[i].properties.principalId
    principalType: 'ServicePrincipal'
  }
}]

output keyVaultId string = kv.id
output keyVaultName string = kv.name
output keyVaultUri string = kv.properties.vaultUri
output storageKeyName string = keys[0].name
output postgresKeyUri string = keys[1].properties.keyUriWithVersion
output vaultKekUri string = keys[2].properties.keyUri
output identities object = {
  api: { id: identities[0].id, clientId: identities[0].properties.clientId, principalId: identities[0].properties.principalId, name: identities[0].name }
  worker: { id: identities[1].id, clientId: identities[1].properties.clientId, principalId: identities[1].properties.principalId, name: identities[1].name }
  vault: { id: identities[2].id, clientId: identities[2].properties.clientId, principalId: identities[2].properties.principalId, name: identities[2].name }
  pseudonymizer: { id: identities[3].id, clientId: identities[3].properties.clientId, principalId: identities[3].properties.principalId, name: identities[3].name }
  web: { id: identities[4].id, clientId: identities[4].properties.clientId, principalId: identities[4].properties.principalId, name: identities[4].name }
  cmk: { id: identities[5].id, clientId: identities[5].properties.clientId, principalId: identities[5].properties.principalId, name: identities[5].name }
  dbadmin: { id: identities[6].id, clientId: identities[6].properties.clientId, principalId: identities[6].properties.principalId, name: identities[6].name }
}
