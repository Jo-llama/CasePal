# ADR-0014: Azure Container Apps in a VNet

Status: accepted (2026-11-24)

## Decision

Services run on Azure Container Apps (internal environment in a VNet) behind Front Door Premium with WAF and private link. PostgreSQL Flexible Server, Blob, Key Vault, Azure OpenAI (Data Zone EU), AI Search, AI Language and Document Intelligence through private endpoints; managed identities only. The firm applies for Azure OpenAI modified abuse monitoring so prompts are not stored for abuse review (§ 203 StGB, § 43e BRAO).

## Consequences

No keys in code; the abuse-monitoring exemption is an organisational prerequisite for production.
