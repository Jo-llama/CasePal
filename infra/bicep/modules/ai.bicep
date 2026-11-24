// Azure OpenAI (Data Zone EU), AI Language (PII), Document Intelligence, AI Search.
// No local auth (keys disabled), private endpoints only, roles per managed identity.
param prefix string
param location string
param subnetId string
param zoneIds object
param identities object
param chatModel string = 'gpt-4.1'
param chatModelVersion string = '2025-04-14'
param chatCapacity int = 50
param embeddingModel string = 'text-embedding-3-small'
param embeddingModelVersion string = '1'
param embeddingCapacity int = 50
param searchSku string = 'standard'
param tags object = {}

var suffix = uniqueString(resourceGroup().id)

resource openai 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: '${prefix}-openai-${suffix}'
  location: location
  tags: tags
  kind: 'OpenAI'
  sku: { name: 'S0' }
  properties: {
    customSubDomainName: '${prefix}-openai-${suffix}'
    disableLocalAuth: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { defaultAction: 'Deny' }
  }
}

// Data Zone EU: processing stays inside the EU data zone (brief §5).
resource chat 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: openai
  name: 'chat'
  sku: { name: 'DataZoneStandard', capacity: chatCapacity }
  properties: {
    model: { format: 'OpenAI', name: chatModel, version: chatModelVersion }
    raiPolicyName: 'Microsoft.DefaultV2'
  }
}

resource embedding 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: openai
  name: 'embedding'
  sku: { name: 'DataZoneStandard', capacity: embeddingCapacity }
  properties: {
    model: { format: 'OpenAI', name: embeddingModel, version: embeddingModelVersion }
  }
  dependsOn: [chat]
}

resource language 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: '${prefix}-language-${suffix}'
  location: location
  tags: tags
  kind: 'TextAnalytics'
  sku: { name: 'S' }
  properties: {
    customSubDomainName: '${prefix}-language-${suffix}'
    disableLocalAuth: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { defaultAction: 'Deny' }
  }
}

resource docintel 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: '${prefix}-docintel-${suffix}'
  location: location
  tags: tags
  kind: 'FormRecognizer'
  sku: { name: 'S0' }
  properties: {
    customSubDomainName: '${prefix}-docintel-${suffix}'
    disableLocalAuth: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { defaultAction: 'Deny' }
  }
}

resource search 'Microsoft.Search/searchServices@2023-11-01' = {
  name: '${prefix}-search-${suffix}'
  location: location
  tags: tags
  sku: { name: searchSku }
  properties: {
    replicaCount: 1
    partitionCount: 1
    hostingMode: 'default'
    publicNetworkAccess: 'disabled'
    disableLocalAuth: true
    semanticSearch: 'disabled'
  }
}

module peOpenai 'private-endpoint.bicep' = {
  name: '${prefix}-openai-pe'
  params: { name: '${prefix}-openai-pe', location: location, subnetId: subnetId, resourceId: openai.id, groupId: 'account', zoneId: zoneIds.openai, tags: tags }
}
module peLanguage 'private-endpoint.bicep' = {
  name: '${prefix}-language-pe'
  params: { name: '${prefix}-language-pe', location: location, subnetId: subnetId, resourceId: language.id, groupId: 'account', zoneId: zoneIds.cognitive, tags: tags }
}
module peDocintel 'private-endpoint.bicep' = {
  name: '${prefix}-docintel-pe'
  params: { name: '${prefix}-docintel-pe', location: location, subnetId: subnetId, resourceId: docintel.id, groupId: 'account', zoneId: zoneIds.cognitive, tags: tags }
}
module peSearch 'private-endpoint.bicep' = {
  name: '${prefix}-search-pe'
  params: { name: '${prefix}-search-pe', location: location, subnetId: subnetId, resourceId: search.id, groupId: 'searchService', zoneId: zoneIds.search, tags: tags }
}

var openaiUser = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
var cognitiveUser = 'a97b65f3-24c7-4388-baec-2e87135dc908'
var searchDataContributor = '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
var searchDataReader = '1407120a-92aa-4202-b7e9-c0e197c71c8f'
var searchServiceContributor = '7ca78c08-252a-4471-8644-bb5ff32d4ba0'

resource openaiRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for who in ['api', 'worker']: {
  scope: openai
  name: guid(openai.id, identities[who].principalId, openaiUser)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', openaiUser)
    principalId: identities[who].principalId
    principalType: 'ServicePrincipal'
  }
}]

resource languageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: language
  name: guid(language.id, identities.pseudonymizer.principalId, cognitiveUser)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cognitiveUser)
    principalId: identities.pseudonymizer.principalId
    principalType: 'ServicePrincipal'
  }
}

resource docintelRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for who in ['api', 'worker']: {
  scope: docintel
  name: guid(docintel.id, identities[who].principalId, cognitiveUser)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cognitiveUser)
    principalId: identities[who].principalId
    principalType: 'ServicePrincipal'
  }
}]

resource searchWorkerRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for role in [searchDataContributor, searchServiceContributor]: {
  scope: search
  name: guid(search.id, identities.worker.principalId, role)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
    principalId: identities.worker.principalId
    principalType: 'ServicePrincipal'
  }
}]

resource searchApiRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: search
  name: guid(search.id, identities.api.principalId, searchDataReader)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', searchDataReader)
    principalId: identities.api.principalId
    principalType: 'ServicePrincipal'
  }
}

output openaiEndpoint string = openai.properties.endpoint
output languageEndpoint string = language.properties.endpoint
output documentIntelligenceEndpoint string = docintel.properties.endpoint
output searchEndpoint string = 'https://${search.name}.search.windows.net'
output chatDeployment string = chat.name
output embeddingDeployment string = embedding.name
