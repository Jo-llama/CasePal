// Azure Communication Services for the one-time code (e-mail + SMS), data location Germany.
param prefix string
param identities object
@description('Empty: Azure-managed domain (test/dev). Production: the firm\'s verified domain.')
param emailDomain string = ''
param tags object = {}

resource emailService 'Microsoft.Communication/emailServices@2023-04-01' = {
  name: '${prefix}-email'
  location: 'global'
  tags: tags
  properties: { dataLocation: 'Germany' }
}

resource domain 'Microsoft.Communication/emailServices/domains@2023-04-01' = {
  parent: emailService
  name: empty(emailDomain) ? 'AzureManagedDomain' : emailDomain
  location: 'global'
  tags: tags
  properties: {
    domainManagement: empty(emailDomain) ? 'AzureManaged' : 'CustomerManaged'
    userEngagementTracking: 'Disabled'
  }
}

resource acs 'Microsoft.Communication/communicationServices@2023-04-01' = {
  name: '${prefix}-acs'
  location: 'global'
  tags: tags
  properties: {
    dataLocation: 'Germany'
    linkedDomains: [domain.id]
  }
}

var commOwner = '09976791-48a7-449e-bb21-39d1a415f350' // Communication and Email Service Owner

resource roles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for who in ['api', 'worker']: {
  scope: acs
  name: guid(acs.id, identities[who].principalId, commOwner)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', commOwner)
    principalId: identities[who].principalId
    principalType: 'ServicePrincipal'
  }
}]

output endpoint string = 'https://${acs.properties.hostName}'
output senderDomain string = domain.properties.mailFromSenderDomain
