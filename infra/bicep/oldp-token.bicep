// The Open Legal Data API token in Key Vault (docs/deployment.md, "Open Legal Data token").
// Unlike the generated keys in secrets.bicep, Open Legal Data issues it, so an operator runs
// this once per environment (and again to rotate it). Through the ARM control plane, because
// the vault's data plane is private. Then set OLDP_TOKEN_IN_KEYVAULT=true on the GitHub
// environment so the worker references the secret; before that it would not start.
param keyVaultName string
@secure()
param oldpApiToken string

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

resource secret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'oldp-api-token'
  properties: { value: oldpApiToken, contentType: 'api-token' }
}
