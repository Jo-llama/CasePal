from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from casepal_core.settings import Environment, LLMProvider, Settings

KEY = SecretStr("ab" * 32)


def test_local_defaults_are_mock() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.env is Environment.LOCAL
    assert s.llm_provider is LLMProvider.MOCK
    assert len(s.receipt_key_bytes()) == 32


def test_deployed_env_requires_azure() -> None:
    with pytest.raises(ValidationError, match="azure LLM provider"):
        Settings(_env_file=None, env=Environment.PROD, receipt_key=KEY)  # type: ignore[call-arg]


def test_deployed_env_refuses_api_key() -> None:
    with pytest.raises(ValidationError, match="managed identity"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            env=Environment.PROD,
            receipt_key=KEY,
            llm_provider=LLMProvider.AZURE,
            azure_openai_endpoint="https://aoai.example.invalid",
            azure_openai_chat_deployment="chat",
            azure_openai_api_key=SecretStr("not-allowed"),
        )


def test_deployed_env_requires_receipt_key() -> None:
    with pytest.raises(ValidationError, match="receipt_key"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            env=Environment.DEV,
            llm_provider=LLMProvider.AZURE,
            azure_openai_endpoint="https://aoai.example.invalid",
            azure_openai_chat_deployment="chat",
        )
