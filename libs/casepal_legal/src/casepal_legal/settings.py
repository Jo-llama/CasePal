"""Settings for legal ingestion and search (prefix ``CASEPAL_``)."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr, model_validator

from casepal_core.settings import Settings, _repo_root


class IndexBackend(StrEnum):
    MEMORY = "memory"
    PGVECTOR = "pgvector"
    AZURE = "azure"


class LegalSettings(Settings):
    legal_index: IndexBackend = IndexBackend.PGVECTOR
    app_database_url: str = "sqlite+pysqlite:///:memory:"
    legal_sources_config: Path = Field(
        default_factory=lambda: _repo_root() / "config" / "legal" / "sources.yaml"
    )
    legal_cache_dir: Path = Field(default_factory=lambda: _repo_root() / ".data" / "legal-cache")

    oldp_api_token: SecretStr | None = None

    azure_search_endpoint: str = ""
    azure_search_index: str = "casepal-legal"
    # Local experiments only; deployed environments use the managed identity.
    azure_search_api_key: SecretStr | None = None

    @model_validator(mode="after")
    def _check_legal(self) -> LegalSettings:
        if self.env.is_deployed:
            if self.legal_index is not IndexBackend.AZURE:
                raise ValueError("deployed environments must use Azure AI Search")
            if self.azure_search_api_key and self.azure_search_api_key.get_secret_value():
                raise ValueError("search API keys are not allowed when deployed")
        if self.legal_index is IndexBackend.AZURE and not self.azure_search_endpoint:
            raise ValueError("azure index needs CASEPAL_AZURE_SEARCH_ENDPOINT")
        return self
