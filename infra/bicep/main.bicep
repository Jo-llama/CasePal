// CasePal — one deployment per firm and environment (ADR-0014, ADR-0016, ADR-0023).
// Region: Germany West Central. Azure OpenAI as Data Zone EU deployment. Private endpoints,
// managed identities (no keys in code or config), Key Vault with customer-managed keys,
// Front Door with WAF, Defender for Storage malware scanning, Log Analytics.
//
//   az deployment group create -g <rg> -f infra/bicep/main.bicep -p infra/bicep/env/<env>.bicepparam
targetScope = 'resourceGroup'

@allowed(['dev', 'staging', 'prod'])
param envName string
param location string = 'germanywestcentral'
@description('Short firm/workload prefix, e.g. "cp-kanzlei". The env name is appended.')
param prefix string
@description('Image tag to deploy (git SHA, set by the deploy workflow).')
param imageTag string
@description('Entra group administering Postgres (contains the deployment principal).')
param postgresAdminGroupId string
param postgresAdminGroupName string
@description('Deployment principal (GitHub OIDC); may push images.')
param deployPrincipalId string = ''
@description('Entra app registrations (infra/entra/setup-app-registrations.sh).')
param apiAudience string
param vaultAudience string
param pseudonymizerAudience string
param vaultAppId string
param pseudonymizerAppId string
@description('Empty: Azure-managed e-mail domain (dev). Production: the firm\'s verified domain.')
param emailDomain string = ''
param smsSender string = ''
param staffAllowedIps array = []
param postgresHighAvailability bool = false
param chatModel string = 'gpt-4.1'
param chatModelVersion string = '2025-04-14'
@description('false on the first run: everything except the apps (images are pushed afterwards).')
param deployApps bool = true
@description('true once oldp-token.bicep has put the Open Legal Data token into Key Vault.')
param oldpTokenInKeyVault bool = false

var name = '${prefix}-${envName}'
var tags = { workload: 'casepal', environment: envName, 'data-classification': 'confidential' }

module monitoring 'modules/monitoring.bicep' = {
  name: 'monitoring'
  params: { prefix: name, location: location, tags: tags }
}

module network 'modules/network.bicep' = {
  name: 'network'
  params: { prefix: name, location: location, tags: tags }
}

module security 'modules/security.bicep' = {
  name: 'security'
  params: {
    prefix: name
    location: location
    subnetId: network.outputs.privateEndpointSubnetId
    keyVaultZoneId: network.outputs.zoneIds.keyVault
    tags: tags
  }
}

module storage 'modules/storage.bicep' = {
  name: 'storage'
  params: {
    prefix: name
    location: location
    subnetId: network.outputs.privateEndpointSubnetId
    blobZoneId: network.outputs.zoneIds.blob
    keyVaultUri: security.outputs.keyVaultUri
    keyName: security.outputs.storageKeyName
    cmkIdentityId: security.outputs.identities.cmk.id
    identities: security.outputs.identities
    tags: tags
  }
}

module postgres 'modules/postgres.bicep' = {
  name: 'postgres'
  params: {
    prefix: name
    location: location
    subnetId: network.outputs.postgresSubnetId
    postgresZoneId: network.outputs.zoneIds.postgres
    cmkIdentityId: security.outputs.identities.cmk.id
    postgresKeyUri: security.outputs.postgresKeyUri
    adminObjectId: postgresAdminGroupId
    adminName: postgresAdminGroupName
    dbAdminPrincipalId: security.outputs.identities.dbadmin.principalId
    dbAdminName: security.outputs.identities.dbadmin.name
    highAvailability: postgresHighAvailability
    tags: tags
  }
}

module ai 'modules/ai.bicep' = {
  name: 'ai'
  params: {
    prefix: name
    location: location
    subnetId: network.outputs.privateEndpointSubnetId
    zoneIds: network.outputs.zoneIds
    identities: security.outputs.identities
    chatModel: chatModel
    chatModelVersion: chatModelVersion
    tags: tags
  }
}

module communication 'modules/communication.bicep' = {
  name: 'communication'
  params: { prefix: name, identities: security.outputs.identities, emailDomain: emailDomain, tags: tags }
}

module registry 'modules/registry.bicep' = {
  name: 'registry'
  params: {
    prefix: name
    location: location
    subnetId: network.outputs.privateEndpointSubnetId
    acrZoneId: network.outputs.zoneIds.acr
    identities: security.outputs.identities
    pushPrincipalId: deployPrincipalId
    tags: tags
  }
}

module environment 'modules/environment.bicep' = {
  name: 'environment'
  params: {
    prefix: name
    location: location
    subnetId: network.outputs.appsSubnetId
    workspaceId: monitoring.outputs.id
    tags: tags
  }
}

module frontdoor 'modules/frontdoor.bicep' = {
  name: 'frontdoor'
  params: {
    prefix: name
    location: location
    environmentId: environment.outputs.id
    environmentDomain: environment.outputs.defaultDomain
    workspaceId: monitoring.outputs.id
    staffAllowedIps: staffAllowedIps
    tags: tags
  }
}

module apps 'modules/apps.bicep' = if (deployApps) {
  name: 'apps'
  params: {
    location: location
    environmentId: environment.outputs.id
    registry: registry.outputs.loginServer
    imageTag: imageTag
    identities: security.outputs.identities
    keyVaultUri: security.outputs.keyVaultUri
    envName: envName
    intakeHost: frontdoor.outputs.intakeHost
    staffHost: frontdoor.outputs.staffHost
    postgresHost: postgres.outputs.host
    blobEndpoint: storage.outputs.blobEndpoint
    vaultKekUri: security.outputs.vaultKekUri
    openaiEndpoint: ai.outputs.openaiEndpoint
    chatDeployment: ai.outputs.chatDeployment
    embeddingDeployment: ai.outputs.embeddingDeployment
    languageEndpoint: ai.outputs.languageEndpoint
    documentIntelligenceEndpoint: ai.outputs.documentIntelligenceEndpoint
    searchEndpoint: ai.outputs.searchEndpoint
    acsEndpoint: communication.outputs.endpoint
    acsEmailSender: 'DoNotReply@${communication.outputs.senderDomain}'
    acsSmsSender: smsSender
    apiAudience: apiAudience
    vaultAudience: vaultAudience
    pseudonymizerAudience: pseudonymizerAudience
    vaultAppId: vaultAppId
    pseudonymizerAppId: pseudonymizerAppId
    apiMinReplicas: envName == 'prod' ? 2 : 1
    oldpTokenInKeyVault: oldpTokenInKeyVault
    tags: tags
  }
}

output intakeUrl string = 'https://${frontdoor.outputs.intakeHost}'
output staffUrl string = 'https://${frontdoor.outputs.staffHost}'
output exportUrl string = 'https://${frontdoor.outputs.exportHost}/export/v1'
output registry string = registry.outputs.loginServer
output keyVaultName string = security.outputs.keyVaultName
output postgresServer string = postgres.outputs.serverName
output postgresHost string = postgres.outputs.host
output identities object = security.outputs.identities
output environmentId string = environment.outputs.id
