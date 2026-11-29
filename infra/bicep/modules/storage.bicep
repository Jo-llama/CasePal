// Blob storage: CMK, private, no shared keys; Defender malware scanning; WORM audit container.
param prefix string
param location string
param subnetId string
param blobZoneId string
param keyVaultUri string
param keyName string
param cmkIdentityId string
param identities object
param auditRetentionDays int = 3653
param defenderCapGbPerMonth int = 100
param tags object = {}

resource account 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: take('${replace(prefix, '-', '')}st${uniqueString(resourceGroup().id)}', 24)
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: { name: 'Standard_ZRS' }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${cmkIdentityId}': {} }
  }
  properties: {
    accessTier: 'Hot'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false // Entra ID only
    defaultToOAuthAuthentication: true
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { defaultAction: 'Deny', bypass: 'AzureServices' }
    encryption: {
      keySource: 'Microsoft.Keyvault'
      identity: { userAssignedIdentity: cmkIdentityId }
      keyvaultproperties: { keyvaulturi: keyVaultUri, keyname: keyName }
      requireInfrastructureEncryption: true
      services: { blob: { enabled: true, keyType: 'Account' } }
    }
  }
}

resource blobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: account
  name: 'default'
  properties: {
    isVersioningEnabled: true
    deleteRetentionPolicy: { enabled: true, days: 7 }
    containerDeleteRetentionPolicy: { enabled: true, days: 7 }
  }
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [for c in ['originals', 'redacted', 'exports', 'audit', 'quarantine']: {
  parent: blobs
  name: c
  properties: { publicAccess: 'None' }
}]

// Audit mirror: time-based retention (WORM). Created unlocked; lock it after the first
// production verification (irreversible) — see docs/deployment.md.
resource auditWorm 'Microsoft.Storage/storageAccounts/blobServices/containers/immutabilityPolicies@2023-05-01' = {
  parent: containers[3]
  name: 'default'
  properties: {
    immutabilityPeriodSinceCreationInDays: auditRetentionDays
    allowProtectedAppendWrites: false
  }
}

resource lifecycle 'Microsoft.Storage/storageAccounts/managementPolicies@2023-05-01' = {
  parent: account
  name: 'default'
  properties: {
    policy: {
      rules: [
        {
          name: 'quarantine-1-day'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: { blobTypes: ['blockBlob'], prefixMatch: ['quarantine/'] }
            actions: { baseBlob: { delete: { daysAfterCreationGreaterThan: 1 } }, version: { delete: { daysAfterCreationGreaterThan: 1 } } }
          }
        }
        {
          name: 'exports-30-days'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: { blobTypes: ['blockBlob'], prefixMatch: ['exports/'] }
            actions: { baseBlob: { delete: { daysAfterCreationGreaterThan: 30 } }, version: { delete: { daysAfterCreationGreaterThan: 1 } } }
          }
        }
        {
          name: 'old-versions'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: { blobTypes: ['blockBlob'], prefixMatch: ['originals/', 'redacted/'] }
            actions: { version: { delete: { daysAfterCreationGreaterThan: 7 } } }
          }
        }
      ]
    }
  }
}

// Defender for Storage: on-upload malware scanning writes the verdict as blob index tag
// "Malware Scanning scan result" (read by DefenderQuarantineScanner).
resource defender 'Microsoft.Security/defenderForStorageSettings@2022-12-01-preview' = {
  scope: account
  name: 'current'
  properties: {
    isEnabled: true
    overrideSubscriptionLevelSettings: true
    malwareScanning: { onUpload: { isEnabled: true, capGBPerMonth: defenderCapGbPerMonth } }
    sensitiveDataDiscovery: { isEnabled: false }
  }
}

module pe 'private-endpoint.bicep' = {
  name: '${prefix}-blob-pe'
  params: {
    name: '${prefix}-blob-pe'
    location: location
    subnetId: subnetId
    resourceId: account.id
    groupId: 'blob'
    zoneId: blobZoneId
    tags: tags
  }
}

var blobContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var blobOwner = 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b' // includes reading blob index tags

resource appBlobRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for who in ['api', 'worker']: {
  scope: account
  name: guid(account.id, identities[who].principalId, blobContributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobContributor)
    principalId: identities[who].principalId
    principalType: 'ServicePrincipal'
  }
}]

resource quarantineRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for who in ['api', 'worker']: {
  scope: containers[4]
  name: guid(containers[4].id, identities[who].principalId, blobOwner)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobOwner)
    principalId: identities[who].principalId
    principalType: 'ServicePrincipal'
  }
}]

resource vaultAuditRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: containers[3]
  name: guid(containers[3].id, identities.vault.principalId, blobContributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobContributor)
    principalId: identities.vault.principalId
    principalType: 'ServicePrincipal'
  }
}

output accountName string = account.name
output blobEndpoint string = account.properties.primaryEndpoints.blob
output accountId string = account.id
