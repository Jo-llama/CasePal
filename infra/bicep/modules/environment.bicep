// Container Apps environment in the VNet: no public access (Front Door reaches the web apps over
// private link), encrypted traffic between apps, logs to Log Analytics via Azure Monitor.
param prefix string
param location string
param subnetId string
param workspaceId string
param tags object = {}

// 2025-02-02-preview: publicNetworkAccess (private endpoints for Front Door) needs this API.
resource env 'Microsoft.App/managedEnvironments@2025-02-02-preview' = {
  name: '${prefix}-cae'
  location: location
  tags: tags
  properties: {
    vnetConfiguration: { infrastructureSubnetId: subnetId, internal: false }
    publicNetworkAccess: 'Disabled'
    workloadProfiles: [{ name: 'Consumption', workloadProfileType: 'Consumption' }]
    peerTrafficConfiguration: { encryption: { enabled: true } }
    appLogsConfiguration: { destination: 'azure-monitor' }
    zoneRedundant: true
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: env
  name: 'to-log-analytics'
  properties: {
    workspaceId: workspaceId
    logs: [{ categoryGroup: 'allLogs', enabled: true }]
    metrics: [{ category: 'AllMetrics', enabled: true }]
  }
}

output id string = env.id
output defaultDomain string = env.properties.defaultDomain
