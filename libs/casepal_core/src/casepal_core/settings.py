"""Typed settings loaded from environment variables (prefix ``CASEPAL_``)."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    LOCAL = "local"
    CI = "ci"
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"

    @property
    def is_deployed(self) -> bool:
        return self in {Environment.DEV, Environment.STAGING, Environment.PROD}


class LLMProvider(StrEnum):
    MOCK = "mock"
    AZURE = "azure"


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "prompts").is_dir():
            return parent
    return Path.cwd()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CASEPAL_", env_file=".env", extra="ignore")

    env: Environment = Environment.LOCAL

    # ADR-0002: HMAC key for receipts on sealed text. Must be set outside local/ci.
    receipt_key: SecretStr = Field(default=SecretStr(""))

    prompts_dir: Path = Field(default_factory=lambda: _repo_root() / "prompts")

    llm_provider: LLMProvider = LLMProvider.MOCK
    # Mock provider only: answers follow this script file (local demo without a model endpoint).
    llm_mock_script: str = ""
    azure_openai_endpoint: str = ""
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_chat_deployment: str = ""
    azure_openai_embedding_deployment: str = ""
    # Azure (ADR-0023): user-assigned managed identity of this container; Postgres via Entra.
    managed_identity_client_id: str = ""
    database_entra_auth: bool = False
    # One dimension for the embedding model and the legal index (pgvector / Azure AI Search).
    embedding_dim: int = Field(default=1536, ge=8, le=2000)
    # Local convenience only; refused in deployed environments (managed identity there).
    azure_openai_api_key: SecretStr | None = None

    @model_validator(mode="after")
    def _check_security_invariants(self) -> Settings:
        if self.env.is_deployed:
            if self.llm_provider is not LLMProvider.AZURE:
                raise ValueError("deployed environments must use the azure LLM provider")
            if (
                self.azure_openai_api_key is not None
                and self.azure_openai_api_key.get_secret_value()
            ):
                raise ValueError(
                    "API keys are not allowed in deployed environments; use managed identity"
                )
            if len(self.receipt_key.get_secret_value()) < 64:
                raise ValueError(
                    "receipt_key must be at least 32 bytes (64 hex chars) when deployed"
                )
        if self.llm_provider is LLMProvider.AZURE and not (
            self.azure_openai_endpoint and self.azure_openai_chat_deployment
        ):
            raise ValueError("azure provider needs endpoint and chat deployment")
        if self.llm_mock_script and self.llm_provider is not LLMProvider.MOCK:
            raise ValueError("a mock script needs the mock provider")
        return self

    def receipt_key_bytes(self) -> bytes:
        raw = self.receipt_key.get_secret_value()
        if not raw:
            if self.env.is_deployed:  # pragma: no cover - guarded by the validator
                raise ValueError("receipt_key missing")
            # Local/CI: an ephemeral key is fine — receipts never outlive the process.
            import secrets

            return secrets.token_bytes(32)
        return bytes.fromhex(raw)
