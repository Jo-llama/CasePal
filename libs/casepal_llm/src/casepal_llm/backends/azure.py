"""Azure OpenAI backend (Data Zone EU deployment). Managed identity by default; no keys in code."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

from azure.identity.aio import DefaultAzureCredential, get_bearer_token_provider
from openai import AsyncAzureOpenAI

from casepal_llm.backends.base import (
    WireChunk,
    WireEmbeddingRequest,
    WireRequest,
    WireResponse,
    WireToolCall,
)

_SCOPE = "https://cognitiveservices.azure.com/.default"


class AzureOpenAIBackend:
    name = "azure_openai"

    def __init__(
        self,
        *,
        endpoint: str,
        api_version: str,
        chat_deployment: str,
        embedding_deployment: str,
        embedding_dim: int | None = None,
        api_key: str | None = None,
    ) -> None:
        self._chat_deployment = chat_deployment
        self._embedding_deployment = embedding_deployment
        self._embedding_dim = embedding_dim  # text-embedding-3-*: shortened vectors via dimensions
        if api_key:
            # Local development only; Settings refuses keys in deployed environments.
            self._client = AsyncAzureOpenAI(
                azure_endpoint=endpoint, api_version=api_version, api_key=api_key
            )
        else:
            token_provider = get_bearer_token_provider(DefaultAzureCredential(), _SCOPE)
            self._client = AsyncAzureOpenAI(
                azure_endpoint=endpoint,
                api_version=api_version,
                azure_ad_token_provider=token_provider,
            )

    def _kwargs(self, request: WireRequest) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self._chat_deployment,
            "messages": request.messages,
            "max_completion_tokens": request.max_output_tokens,
        }
        if request.tools:
            kwargs["tools"] = request.tools
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        return kwargs

    async def complete(self, request: WireRequest) -> WireResponse:
        response = await self._client.chat.completions.create(**self._kwargs(request))
        choice = response.choices[0].message
        tool_calls = [
            WireToolCall(id=tc.id, name=tc.function.name, arguments=tc.function.arguments)
            for tc in (choice.tool_calls or [])
            if tc.type == "function"
        ]
        usage = response.usage
        cached = 0
        if usage and usage.prompt_tokens_details and usage.prompt_tokens_details.cached_tokens:
            cached = usage.prompt_tokens_details.cached_tokens
        return WireResponse(
            text=choice.content or "",
            tool_calls=tool_calls,
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
            cached_input_tokens=cached,
        )

    async def stream(self, request: WireRequest) -> AsyncIterator[WireChunk]:
        stream = await self._client.chat.completions.create(
            **self._kwargs(request), stream=True, stream_options={"include_usage": True}
        )
        text_parts: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        input_tokens = output_tokens = cached = 0
        async for chunk in stream:
            if chunk.usage:
                input_tokens = chunk.usage.prompt_tokens
                output_tokens = chunk.usage.completion_tokens
                details = chunk.usage.prompt_tokens_details
                cached = (details.cached_tokens or 0) if details else 0
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                text_parts.append(delta.content)
                yield WireChunk(text_delta=delta.content)
            for tc in delta.tool_calls or []:
                slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["arguments"] += tc.function.arguments
        yield WireChunk(
            final=WireResponse(
                text="".join(text_parts),
                tool_calls=[WireToolCall(**calls[i]) for i in sorted(calls)],
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_input_tokens=cached,
            )
        )

    async def embed(self, request: WireEmbeddingRequest) -> Sequence[Sequence[float]]:
        extra: dict[str, Any] = {"dimensions": self._embedding_dim} if self._embedding_dim else {}
        response = await self._client.embeddings.create(
            model=self._embedding_deployment, input=request.inputs, **extra
        )
        return [item.embedding for item in response.data]
