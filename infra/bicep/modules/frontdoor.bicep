// Azure Front Door Premium with WAF (brief §5). Three endpoints, private link to the apps:
//   intake  → casepal-intake-web (public client entry; rate limits on code entry)
//   staff   → casepal-staff-web (Entra ID sign-in; optional IP allowlist)
//   export  → casepal-api, path /export/v1/* only (DMS integration)
// The api itself is never routed otherwise; staff and admin APIs are reached via staff-web.
param prefix string
param location string
param environmentId string
param environmentDomain string
param workspaceId string
@description('Optional CIDR allowlist for the staff panel and the export API (e.g. firm network).')
param staffAllowedIps array = []
param tags object = {}

var origins = [
  { key: 'intake', app: 'casepal-intake-web', patterns: ['/*'] }
  { key: 'staff', app: 'casepal-staff-web', patterns: ['/*'] }
  { key: 'export', app: 'casepal-api', patterns: ['/export/v1/*'] }
]

resource profile 'Microsoft.Cdn/profiles@2024-02-01' = {
  name: '${prefix}-afd'
  location: 'global'
  tags: tags
  sku: { name: 'Premium_AzureFrontDoor' }
}

resource waf 'Microsoft.Network/FrontDoorWebApplicationFirewallPolicies@2024-02-01' = {
  name: '${replace(prefix, '-', '')}waf'
  location: 'global'
  tags: tags
  sku: { name: 'Premium_AzureFrontDoor' }
  properties: {
    policySettings: {
      enabledState: 'Enabled'
      mode: 'Prevention'
      requestBodyCheck: 'Enabled'
    }
    managedRules: {
      managedRuleSets: [
        { ruleSetType: 'Microsoft_DefaultRuleSet', ruleSetVersion: '2.1', ruleSetAction: 'Block' }
        { ruleSetType: 'Microsoft_BotManagerRuleSet', ruleSetVersion: '1.1' }
      ]
    }
    customRules: {
      rules: concat([
        {
          // brute force on one-time codes: per client IP (the API also locks per invitation)
          name: 'IntakeCodeRateLimit'
          priority: 10
          ruleType: 'RateLimitRule'
          rateLimitDurationInMinutes: 1
          rateLimitThreshold: 20
          action: 'Block'
          matchConditions: [
            {
              matchVariable: 'RequestUri'
              operator: 'Contains'
              matchValue: ['/api/intake/verify', '/api/intake/start']
              transforms: ['Lowercase']
            }
          ]
        }
      ], empty(staffAllowedIps) ? [] : [
        {
          name: 'StaffAndExportFromFirmNetworkOnly'
          priority: 20
          ruleType: 'MatchRule'
          action: 'Block'
          matchConditions: [
            {
              matchVariable: 'RequestHeader'
              selector: 'Host'
              operator: 'BeginsWith'
              matchValue: ['${prefix}-staff', '${prefix}-export']
              transforms: ['Lowercase']
            }
            { matchVariable: 'RemoteAddr', operator: 'IPMatch', negateCondition: true, matchValue: staffAllowedIps }
          ]
        }
      ])
    }
  }
}

resource endpoints 'Microsoft.Cdn/profiles/afdEndpoints@2024-02-01' = [for o in origins: {
  parent: profile
  name: '${prefix}-${o.key}'
  location: 'global'
  tags: tags
  properties: { enabledState: 'Enabled' }
}]

resource groups 'Microsoft.Cdn/profiles/originGroups@2024-02-01' = [for o in origins: {
  parent: profile
  name: o.key
  properties: {
    loadBalancingSettings: { sampleSize: 4, successfulSamplesRequired: 3 }
    healthProbeSettings: {
      probePath: o.key == 'export' ? '/healthz' : '/'
      probeProtocol: 'Https'
      probeRequestType: 'HEAD'
      probeIntervalInSeconds: 60
    }
  }
}]

resource originDefs 'Microsoft.Cdn/profiles/originGroups/origins@2024-02-01' = [for (o, i) in origins: {
  parent: groups[i]
  name: o.app
  properties: {
    hostName: '${o.app}.${environmentDomain}'
    originHostHeader: '${o.app}.${environmentDomain}'
    httpsPort: 443
    priority: 1
    weight: 1000
    enforceCertificateNameCheck: true
    // private link to the Container Apps environment (approved by the deploy workflow)
    sharedPrivateLinkResource: {
      privateLink: { id: environmentId }
      groupId: 'managedEnvironments'
      privateLinkLocation: location
      requestMessage: 'CasePal Front Door'
    }
  }
}]

resource routes 'Microsoft.Cdn/profiles/afdEndpoints/routes@2024-02-01' = [for (o, i) in origins: {
  parent: endpoints[i]
  name: o.key
  properties: {
    originGroup: { id: groups[i].id }
    supportedProtocols: ['Https']
    httpsRedirect: 'Disabled'
    forwardingProtocol: 'HttpsOnly'
    linkToDefaultDomain: 'Enabled'
    patternsToMatch: o.patterns
    cacheConfiguration: null // nothing is cached: every response is personal or session-bound
  }
  dependsOn: [originDefs[i]]
}]

resource security 'Microsoft.Cdn/profiles/securityPolicies@2024-02-01' = {
  parent: profile
  name: 'waf'
  properties: {
    parameters: {
      type: 'WebApplicationFirewall'
      wafPolicy: { id: waf.id }
      associations: [
        {
          domains: [for (o, i) in origins: { id: endpoints[i].id }]
          patternsToMatch: ['/*']
        }
      ]
    }
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: profile
  name: 'to-log-analytics'
  properties: {
    workspaceId: workspaceId
    logs: [{ categoryGroup: 'allLogs', enabled: true }]
    metrics: [{ category: 'AllMetrics', enabled: true }]
  }
}

output intakeHost string = endpoints[0].properties.hostName
output staffHost string = endpoints[1].properties.hostName
output exportHost string = endpoints[2].properties.hostName
