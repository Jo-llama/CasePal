// One container app (ADR-0014, ADR-0023): user-assigned identity, Key Vault secrets, no keys.
@description('App name; also the in-environment host name (http://<name>).')
param name string
param location string
param environmentId string
param image string
param identityId string
param identityClientId string
@description('Plain environment variables: [{ name, value }].')
param env array = []
@description('Key Vault secret references: [{ name, keyVaultUrl, envName }].')
param keyVaultSecrets array = []
@allowed(['none', 'internal', 'environment'])
@description('none: no ingress; internal: only other apps in the environment; environment: Front Door via private link.')
param ingress string = 'none'
param targetPort int = 8000
@description('HTTP between apps inside the environment (traffic is encrypted by the environment).')
param allowInsecure bool = false
param minReplicas int = 1
param maxReplicas int = 3
param cpu string = '0.5'
param memory string = '1Gi'
param command array = []
param tags object = {}

var secretEnv = [for s in keyVaultSecrets: { name: s.envName, secretRef: s.name }]

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: name
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      registries: [
        { server: split(image, '/')[0], identity: identityId }
      ]
      secrets: [for s in keyVaultSecrets: { name: s.name, keyVaultUrl: s.keyVaultUrl, identity: identityId }]
      ingress: ingress == 'none' ? null : {
        external: ingress == 'environment'
        targetPort: targetPort
        transport: 'http'
        allowInsecure: allowInsecure
        traffic: [{ latestRevision: true, weight: 100 }]
      }
    }
    template: {
      containers: [
        {
          name: name
          image: image
          command: empty(command) ? null : command
          resources: { cpu: json(cpu), memory: memory }
          env: concat(env, secretEnv, [
            { name: 'AZURE_CLIENT_ID', value: identityClientId }
            { name: 'CASEPAL_MANAGED_IDENTITY_CLIENT_ID', value: identityClientId }
          ])
          probes: ingress == 'none' ? [] : [
            {
              type: 'Liveness'
              httpGet: { path: '/healthz', port: targetPort }
              periodSeconds: 30
            }
          ]
        }
      ]
      scale: { minReplicas: minReplicas, maxReplicas: maxReplicas }
    }
  }
}

output fqdn string = ingress == 'none' ? '' : app.properties.configuration.ingress.fqdn
output name string = app.name
