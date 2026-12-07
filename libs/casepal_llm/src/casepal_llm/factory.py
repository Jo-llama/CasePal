"""Builds the process-wide LLMClient from settings."""

from __future__ import annotations

from pathlib import Path

from casepal_core.prompts import PromptRegistry
from casepal_core.sealed import ReceiptKey
from casepal_core.settings import LLMProvider, Settings
from casepal_llm.backends.base import Backend
from casepal_llm.client import LLMClient


def build_backend(settings: Settings, prompts: PromptRegistry | None = None) -> Backend:
    if settings.llm_provider is LLMProvider.AZURE:
        from casepal_llm.backends.azure import AzureOpenAIBackend

        key = settings.azure_openai_api_key
        return AzureOpenAIBackend(
            endpoint=settings.azure_openai_endpoint,
            api_version=settings.azure_openai_api_version,
            chat_deployment=settings.azure_openai_chat_deployment,
            embedding_deployment=settings.azure_openai_embedding_deployment,
            embedding_dim=settings.embedding_dim,
            api_key=key.get_secret_value() if key is not None else None,
        )
    from casepal_llm.backends.mock import ScriptedBackend

    if settings.llm_mock_script:
        from casepal_llm.backends.script import ScriptResponder, load_script

        responder = ScriptResponder(
            load_script(Path(settings.llm_mock_script)),
            prompts or PromptRegistry(settings.prompts_dir),
        )
        return ScriptedBackend(
            responder=responder, embedding_dim=settings.embedding_dim, name="mock-script"
        )
    return ScriptedBackend(embedding_dim=settings.embedding_dim)


def build_llm_client(
    settings: Settings,
    *,
    receipts: ReceiptKey | None = None,
    backend: Backend | None = None,
    prompts: PromptRegistry | None = None,
) -> LLMClient:
    prompts = prompts or PromptRegistry(settings.prompts_dir)
    return LLMClient(
        backend=backend or build_backend(settings, prompts),
        receipts=receipts or ReceiptKey(settings.receipt_key_bytes()),
        prompts=prompts,
    )
