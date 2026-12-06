// Development environment. Organisation-specific IDs come from the deploy workflow's
// GitHub environment variables (no tenant data in the repository).
using '../main.bicep'

param envName = 'dev'
param prefix = readEnvironmentVariable('CASEPAL_PREFIX', 'casepal')
param imageTag = readEnvironmentVariable('IMAGE_TAG', 'latest')
param postgresAdminGroupId = readEnvironmentVariable('POSTGRES_ADMIN_GROUP_ID', '')
param postgresAdminGroupName = readEnvironmentVariable('POSTGRES_ADMIN_GROUP_NAME', '')
param deployPrincipalId = readEnvironmentVariable('DEPLOY_PRINCIPAL_ID', '')
param apiAudience = readEnvironmentVariable('ENTRA_API_AUDIENCE', '')
param vaultAudience = readEnvironmentVariable('ENTRA_VAULT_AUDIENCE', '')
param pseudonymizerAudience = readEnvironmentVariable('ENTRA_PSEUDONYMIZER_AUDIENCE', '')
param vaultAppId = readEnvironmentVariable('ENTRA_VAULT_APP_ID', '')
param pseudonymizerAppId = readEnvironmentVariable('ENTRA_PSEUDONYMIZER_APP_ID', '')
param emailDomain = '' // Azure-managed domain for tests
param postgresHighAvailability = false
param oldpTokenInKeyVault = readEnvironmentVariable('OLDP_TOKEN_IN_KEYVAULT', 'false') == 'true' // after oldp-token.bicep
