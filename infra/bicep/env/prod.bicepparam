// Production. Organisation-specific values come from the GitHub "prod" environment variables;
// deployment requires approval (environment protection rule).
using '../main.bicep'

param envName = 'prod'
param prefix = readEnvironmentVariable('CASEPAL_PREFIX', 'casepal')
param imageTag = readEnvironmentVariable('IMAGE_TAG', '')
param postgresAdminGroupId = readEnvironmentVariable('POSTGRES_ADMIN_GROUP_ID', '')
param postgresAdminGroupName = readEnvironmentVariable('POSTGRES_ADMIN_GROUP_NAME', '')
param deployPrincipalId = readEnvironmentVariable('DEPLOY_PRINCIPAL_ID', '')
param apiAudience = readEnvironmentVariable('ENTRA_API_AUDIENCE', '')
param vaultAudience = readEnvironmentVariable('ENTRA_VAULT_AUDIENCE', '')
param pseudonymizerAudience = readEnvironmentVariable('ENTRA_PSEUDONYMIZER_AUDIENCE', '')
param vaultAppId = readEnvironmentVariable('ENTRA_VAULT_APP_ID', '')
param pseudonymizerAppId = readEnvironmentVariable('ENTRA_PSEUDONYMIZER_APP_ID', '')
param emailDomain = readEnvironmentVariable('EMAIL_DOMAIN', '') // the firm's verified domain
param smsSender = readEnvironmentVariable('SMS_SENDER', '')
param staffAllowedIps = map(filter(split(readEnvironmentVariable('STAFF_ALLOWED_IPS', ''), ','), ip => !empty(trim(ip))), ip => trim(ip))
param postgresHighAvailability = true
param oldpTokenInKeyVault = readEnvironmentVariable('OLDP_TOKEN_IN_KEYVAULT', 'false') == 'true' // after oldp-token.bicep
