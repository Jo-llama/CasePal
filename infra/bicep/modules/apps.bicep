// The CasePal services as container apps, plus migration jobs (ADR-0014, ADR-0023).
// App names are fixed per environment, so in-environment URLs are stable (http://casepal-api).
param location string
param environmentId string
param registry string
param imageTag string
param identities object
param keyVaultUri string
param envName string
param tenantId string = subscription().tenantId
param intakeHost string
param staffHost string
param postgresHost string
param blobEndpoint string
param vaultKekUri string
param openaiEndpoint string
param chatDeployment string
param embeddingDeployment string
param embeddingDim int = 1536
param languageEndpoint string
param documentIntelligenceEndpoint string
param searchEndpoint string
param acsEndpoint string
param acsEmailSender string
param acsSmsSender string = ''
@description('true once oldp-token.bicep has put the Open Legal Data token into Key Vault.')
param oldpTokenInKeyVault bool = false
@description('Entra app registrations (docs/deployment.md): audiences of the API, vault, pseudonymiser.')
param apiAudience string
param vaultAudience string
param pseudonymizerAudience string
@description('Client ids of the vault and pseudonymiser registrations (aud of v2 tokens).')
param vaultAppId string
param pseudonymizerAppId string
param apiMinReplicas int = 2
param tags object = {}

func image(registry string, name string, tag string) string => '${registry}/casepal-${name}:${tag}'

func dbUrl(host string, database string, role string) string =>
  'postgresql+psycopg://${uriComponent(role)}@${host}:5432/${database}?sslmode=require'

func kvSecret(vaultUri string, name string, envName string) object => {
  name: name
  keyVaultUrl: '${vaultUri}secrets/${name}'
  envName: envName
}

var common = [
  { name: 'CASEPAL_ENV', value: envName }
  { name: 'CASEPAL_ENTRA_TENANT_ID', value: tenantId }
  { name: 'CASEPAL_DATABASE_ENTRA_AUTH', value: 'true' }
  { name: 'CASEPAL_SERVICE_AUTH', value: 'entra' }
  { name: 'CASEPAL_STAFF_AUTH', value: 'entra' }
  { name: 'CASEPAL_ENTRA_API_AUDIENCE', value: apiAudience }
]

// api and worker share their configuration (same code, different entry points); each
// connects to Postgres as its own role (the managed identity's name).
var apiShared = concat(common, [
  { name: 'CASEPAL_LLM_PROVIDER', value: 'azure' }
  { name: 'CASEPAL_AZURE_OPENAI_ENDPOINT', value: openaiEndpoint }
  { name: 'CASEPAL_AZURE_OPENAI_CHAT_DEPLOYMENT', value: chatDeployment }
  { name: 'CASEPAL_AZURE_OPENAI_EMBEDDING_DEPLOYMENT', value: embeddingDeployment }
  { name: 'CASEPAL_EMBEDDING_DIM', value: string(embeddingDim) }
  { name: 'CASEPAL_VAULT_URL', value: 'http://casepal-vault' }
  { name: 'CASEPAL_VAULT_SCOPE', value: '${vaultAudience}/.default' }
  { name: 'CASEPAL_PSEUDONYMIZER_URL', value: 'http://casepal-pseudonymizer' }
  { name: 'CASEPAL_PSEUDONYMIZER_SCOPE', value: '${pseudonymizerAudience}/.default' }
  { name: 'CASEPAL_INTAKE_BASE_URL', value: 'https://${intakeHost}' }
  { name: 'CASEPAL_COOKIE_SECURE', value: 'true' }
  { name: 'CASEPAL_BLOB_ACCOUNT_URL', value: blobEndpoint }
  { name: 'CASEPAL_SCANNER', value: 'defender' }
  { name: 'CASEPAL_OCR', value: 'azure_di' }
  { name: 'CASEPAL_DOCUMENT_INTELLIGENCE_ENDPOINT', value: documentIntelligenceEndpoint }
  { name: 'CASEPAL_NOTIFIER', value: 'acs' }
  { name: 'CASEPAL_ACS_ENDPOINT', value: acsEndpoint }
  { name: 'CASEPAL_ACS_EMAIL_SENDER', value: acsEmailSender }
  { name: 'CASEPAL_ACS_SMS_SENDER', value: acsSmsSender }
  { name: 'CASEPAL_JOBS', value: 'procrastinate' }
  { name: 'CASEPAL_LEGAL_INDEX', value: 'azure' }
  { name: 'CASEPAL_AZURE_SEARCH_ENDPOINT', value: searchEndpoint }
])
var apiEnv = concat(apiShared, [
  { name: 'CASEPAL_APP_DATABASE_URL', value: dbUrl(postgresHost, 'casepal_app', identities.api.name) }
])
var workerEnv = concat(apiShared, [
  { name: 'CASEPAL_APP_DATABASE_URL', value: dbUrl(postgresHost, 'casepal_app', identities.worker.name) }
])
var apiSecrets = [
  kvSecret(keyVaultUri, 'receipt-key', 'CASEPAL_RECEIPT_KEY')
  kvSecret(keyVaultUri, 'otp-key', 'CASEPAL_OTP_KEY')
]
var apiSecretEnv = [for s in apiSecrets: { name: s.envName, secretRef: s.name }]
// Only the worker ingests legal sources. Without the token Open Legal Data allows 100 requests
// a day, too few for a nightly listing, so the run ends as source_unavailable.
var workerSecrets = concat(apiSecrets, oldpTokenInKeyVault
  ? [kvSecret(keyVaultUri, 'oldp-api-token', 'CASEPAL_OLDP_API_TOKEN')]
  : [])
// the worker runs the api code: same caller name, same endpoint allowlist in vault/pseudonymiser
var apiCallers = 'api=${identities.api.principalId},api=${identities.worker.principalId}'

module api 'containerapp.bicep' = {
  name: 'app-api'
  params: {
    name: 'casepal-api'
    location: location
    environmentId: environmentId
    image: image(registry, 'api', imageTag)
    identityId: identities.api.id
    identityClientId: identities.api.clientId
    env: apiEnv
    keyVaultSecrets: apiSecrets
    ingress: 'environment' // reachable by the web apps and, for /export/v1/* only, Front Door
    allowInsecure: true // http://casepal-api from the web apps; Front Door uses HTTPS
    minReplicas: apiMinReplicas
    maxReplicas: 6
    cpu: '1.0'
    memory: '2Gi'
    command: ['uvicorn', '--factory', 'casepal_api.main:app', '--host', '0.0.0.0', '--port', '8000', '--no-access-log', '--proxy-headers']
    tags: tags
  }
}

module worker 'containerapp.bicep' = {
  name: 'app-worker'
  params: {
    name: 'casepal-worker'
    location: location
    environmentId: environmentId
    image: image(registry, 'worker', imageTag)
    identityId: identities.worker.id
    identityClientId: identities.worker.clientId
    env: workerEnv
    keyVaultSecrets: workerSecrets
    minReplicas: 1
    maxReplicas: 3
    cpu: '1.0'
    memory: '2Gi'
    tags: tags
  }
}

module vault 'containerapp.bicep' = {
  name: 'app-vault'
  params: {
    name: 'casepal-vault'
    location: location
    environmentId: environmentId
    image: image(registry, 'vault', imageTag)
    identityId: identities.vault.id
    identityClientId: identities.vault.clientId
    env: concat(common, [
      { name: 'CASEPAL_VAULT_DATABASE_URL', value: dbUrl(postgresHost, 'casepal_vault', identities.vault.name) }
      { name: 'CASEPAL_VAULT_KEYVAULT_KEY_ID', value: vaultKekUri }
      { name: 'CASEPAL_VAULT_AUDIENCE', value: '${vaultAudience},${vaultAppId}' }
      { name: 'CASEPAL_VAULT_CALLERS', value: '${apiCallers},pseudonymizer=${identities.pseudonymizer.principalId}' }
      { name: 'CASEPAL_VAULT_AUDIT_BLOB_ACCOUNT_URL', value: blobEndpoint }
    ])
    keyVaultSecrets: [kvSecret(keyVaultUri, 'blind-index-key', 'CASEPAL_VAULT_BLIND_MASTER_KEY')]
    ingress: 'internal'
    allowInsecure: true
    minReplicas: 2
    command: ['uvicorn', '--factory', 'casepal_vault.app:app', '--host', '0.0.0.0', '--port', '8000', '--no-access-log']
    tags: tags
  }
}

module pseudonymizer 'containerapp.bicep' = {
  name: 'app-pseudonymizer'
  params: {
    name: 'casepal-pseudonymizer'
    location: location
    environmentId: environmentId
    image: image(registry, 'pseudonymizer', imageTag)
    identityId: identities.pseudonymizer.id
    identityClientId: identities.pseudonymizer.clientId
    env: concat(common, [
      { name: 'CASEPAL_PSEUDO_AZURE_MODE', value: 'azure' }
      { name: 'CASEPAL_PSEUDO_AZURE_ENDPOINT', value: languageEndpoint }
      { name: 'CASEPAL_PSEUDO_VAULT_URL', value: 'http://casepal-vault' }
      { name: 'CASEPAL_PSEUDO_VAULT_SCOPE', value: '${vaultAudience}/.default' }
      { name: 'CASEPAL_PSEUDO_AUDIENCE', value: '${pseudonymizerAudience},${pseudonymizerAppId}' }
      { name: 'CASEPAL_PSEUDO_CALLERS', value: apiCallers }
    ])
    keyVaultSecrets: [kvSecret(keyVaultUri, 'receipt-key', 'CASEPAL_RECEIPT_KEY')]
    ingress: 'internal'
    allowInsecure: true
    minReplicas: 2
    cpu: '2.0'
    memory: '4Gi' // de_core_news_lg
    tags: tags
  }
}

module intake 'containerapp.bicep' = {
  name: 'app-intake-web'
  params: {
    name: 'casepal-intake-web'
    location: location
    environmentId: environmentId
    image: image(registry, 'intake-web', imageTag)
    identityId: identities.web.id
    identityClientId: identities.web.clientId
    ingress: 'environment'
    targetPort: 3000
    minReplicas: 2
    tags: tags
  }
}

module staff 'containerapp.bicep' = {
  name: 'app-staff-web'
  params: {
    name: 'casepal-staff-web'
    location: location
    environmentId: environmentId
    image: image(registry, 'staff-web', imageTag)
    identityId: identities.web.id
    identityClientId: identities.web.clientId
    ingress: 'environment'
    targetPort: 3001
    minReplicas: 1
    tags: tags
  }
}

// Migrations run as manual jobs from the deploy workflow, before the new revision takes traffic.
resource migrateApp 'Microsoft.App/jobs@2024-03-01' = {
  name: 'casepal-migrate-app'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities.api.id}': {} } }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 1800
      replicaRetryLimit: 0
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [{ server: registry, identity: identities.api.id }]
      secrets: [for s in apiSecrets: { name: s.name, keyVaultUrl: s.keyVaultUrl, identity: identities.api.id }]
    }
    template: {
      containers: [
        {
          name: 'migrate'
          image: image(registry, 'api', imageTag)
          command: ['sh', '-c', 'alembic upgrade head && python -m casepal_api.jobs ensure-schema']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: concat(apiEnv, [
            { name: 'AZURE_CLIENT_ID', value: identities.api.clientId }
            { name: 'CASEPAL_MANAGED_IDENTITY_CLIENT_ID', value: identities.api.clientId }
          ], apiSecretEnv)
        }
      ]
    }
  }
}

resource migrateVault 'Microsoft.App/jobs@2024-03-01' = {
  name: 'casepal-migrate-vault'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities.vault.id}': {} } }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 1800
      replicaRetryLimit: 0
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [{ server: registry, identity: identities.vault.id }]
    }
    template: {
      containers: [
        {
          name: 'migrate'
          image: image(registry, 'vault', imageTag)
          command: ['alembic', 'upgrade', 'head']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: concat(common, [
            { name: 'CASEPAL_VAULT_DATABASE_URL', value: dbUrl(postgresHost, 'casepal_vault', identities.vault.name) }
            { name: 'AZURE_CLIENT_ID', value: identities.vault.clientId }
            { name: 'CASEPAL_MANAGED_IDENTITY_CLIENT_ID', value: identities.vault.clientId }
          ])
        }
      ]
    }
  }
}

// Creates the Entra-backed Postgres roles of the service identities (casepal_api.dbroles);
// run by the deploy workflow before the migrations. Idempotent.
resource dbRoles 'Microsoft.App/jobs@2024-03-01' = {
  name: 'casepal-db-roles'
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities.dbadmin.id}': {} } }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 600
      replicaRetryLimit: 0
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [{ server: registry, identity: identities.dbadmin.id }]
    }
    template: {
      containers: [
        {
          name: 'db-roles'
          image: image(registry, 'api', imageTag)
          command: ['python', '-m', 'casepal_api.dbroles']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'CASEPAL_PG_HOST', value: postgresHost }
            { name: 'CASEPAL_DB_ADMIN_ROLE', value: identities.dbadmin.name }
            { name: 'CASEPAL_MANAGED_IDENTITY_CLIENT_ID', value: identities.dbadmin.clientId }
            { name: 'AZURE_CLIENT_ID', value: identities.dbadmin.clientId }
            {
              name: 'CASEPAL_DB_ROLES'
              value: string({
                api: { name: identities.api.name, oid: identities.api.principalId }
                worker: { name: identities.worker.name, oid: identities.worker.principalId }
                vault: { name: identities.vault.name, oid: identities.vault.principalId }
              })
            }
          ]
        }
      ]
    }
  }
}

output apiName string = api.outputs.name
output intakeAppName string = intake.outputs.name
output staffAppName string = staff.outputs.name
output workerName string = worker.outputs.name
output vaultName string = vault.outputs.name
output pseudonymizerName string = pseudonymizer.outputs.name
output staffHost string = staffHost
