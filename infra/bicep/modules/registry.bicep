// Container registry (premium, private, no admin user); every app identity may pull.
param prefix string
param location string
param subnetId string
param acrZoneId string
param identities object
@description('Principal that pushes images (the deployment pipeline).')
param pushPrincipalId string = ''
param tags object = {}

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: take('${replace(prefix, '-', '')}acr${uniqueString(resourceGroup().id)}', 50)
  location: location
  tags: tags
  sku: { name: 'Premium' }
  properties: {
    adminUserEnabled: false
    publicNetworkAccess: 'Enabled' // pushes from GitHub runners; pulls from the VNet (private endpoint)
    networkRuleBypassOptions: 'AzureServices'
    policies: { quarantinePolicy: { status: 'disabled' } }
  }
}

module pe 'private-endpoint.bicep' = {
  name: '${prefix}-acr-pe'
  params: { name: '${prefix}-acr-pe', location: location, subnetId: subnetId, resourceId: acr.id, groupId: 'registry', zoneId: acrZoneId, tags: tags }
}

var acrPull = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var acrPush = '8311e382-0749-4cb8-b61a-304f252e45ec'

resource pullRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for who in ['api', 'worker', 'vault', 'pseudonymizer', 'web', 'dbadmin']: {
  scope: acr
  name: guid(acr.id, identities[who].principalId, acrPull)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
    principalId: identities[who].principalId
    principalType: 'ServicePrincipal'
  }
}]

resource pushRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(pushPrincipalId)) {
  scope: acr
  name: guid(acr.id, pushPrincipalId, acrPush)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPush)
    principalId: pushPrincipalId
    principalType: 'ServicePrincipal'
  }
}

output loginServer string = acr.properties.loginServer
output name string = acr.name
