// PostgreSQL Flexible Server: private (delegated subnet), Entra ID only, CMK, pgvector.
// Two databases with separate roles (ADR-0004): casepal_app and casepal_vault. The managed
// identities become database roles via infra/postgres/entra-roles.sql (deploy workflow).
param prefix string
param location string
param subnetId string
param postgresZoneId string
param cmkIdentityId string
param postgresKeyUri string
@description('Entra group or principal that administers the server (deployment pipeline).')
param adminObjectId string
param adminName string
@allowed(['User', 'Group', 'ServicePrincipal'])
param adminType string = 'Group'
@description('Managed identity of the casepal-db-roles job (second Entra administrator).')
param dbAdminPrincipalId string
param dbAdminName string
param skuName string = 'Standard_D2ds_v5'
param highAvailability bool = false
param storageGb int = 64
param tenantId string = subscription().tenantId
param tags object = {}

resource server 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: '${prefix}-pg'
  location: location
  tags: tags
  sku: { name: skuName, tier: 'GeneralPurpose' }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${cmkIdentityId}': {} }
  }
  properties: {
    version: '16'
    storage: { storageSizeGB: storageGb, autoGrow: 'Enabled' }
    network: {
      delegatedSubnetResourceId: subnetId
      privateDnsZoneArmResourceId: postgresZoneId
      publicNetworkAccess: 'Disabled'
    }
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'
      tenantId: tenantId
    }
    dataEncryption: {
      type: 'AzureKeyVault'
      primaryKeyURI: postgresKeyUri
      primaryUserAssignedIdentityId: cmkIdentityId
    }
    backup: { backupRetentionDays: 14, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: highAvailability ? 'ZoneRedundant' : 'Disabled' }
  }
}

resource admin 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: server
  name: adminObjectId
  properties: {
    principalName: adminName
    principalType: adminType
    tenantId: tenantId
  }
}

resource dbAdmin 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: server
  name: dbAdminPrincipalId
  properties: { principalName: dbAdminName, principalType: 'ServicePrincipal', tenantId: tenantId }
  dependsOn: [admin]
}

resource extensions 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: server
  name: 'azure.extensions'
  properties: { value: 'VECTOR,PLPGSQL', source: 'user-override' }
  dependsOn: [dbAdmin]
}

resource tls 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: server
  name: 'require_secure_transport'
  properties: { value: 'on', source: 'user-override' }
  dependsOn: [extensions]
}

resource databases 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = [for db in ['casepal_app', 'casepal_vault']: {
  parent: server
  name: db
  properties: { charset: 'UTF8', collation: 'de_DE.utf8' }
  dependsOn: [tls]
}]

output host string = server.properties.fullyQualifiedDomainName
output serverName string = server.name
output serverId string = server.id
