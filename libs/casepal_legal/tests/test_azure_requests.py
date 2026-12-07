"""Offline checks of the requests the Azure AI Search backend sends (the full contract runs
nightly against a real service in test_index_contract.py)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import httpx
import pytest

from casepal_legal.index.azure import AzureSearchIndex, index_definition, odata_filter, simple_query
from casepal_legal.index.base import SearchFilters, SearchRequest

ENDPOINT = "https://search.example.search.windows.net"


def _index(seen: list[httpx.Request], answer: dict[str, Any] | None = None) -> AzureSearchIndex:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=answer or {"value": []})

    async def token() -> str:
        return "entra-token"

    return AzureSearchIndex(
        ENDPOINT, "legal", 4, token_provider=token, transport=httpx.MockTransport(handler)
    )


async def test_hybrid_query_shape_and_managed_identity_auth() -> None:
    seen: list[httpx.Request] = []
    index = _index(seen)
    await index.search(
        SearchRequest(
            "Klagefrist [PERSON_1] + (drei) Wochen",
            vector=[0.1, 0.2, 0.3, 0.4],
            filters=SearchFilters(kinds=("decision",), decided_from=date(2015, 1, 1)),
            top_k=5,
        )
    )
    await index.aclose()
    request = seen[0]
    body = json.loads(request.content)
    assert request.url.path == "/indexes/legal/docs/search"
    assert request.url.params["api-version"] == "2024-07-01"
    assert request.headers["Authorization"] == "Bearer entra-token"
    assert "api-key" not in request.headers
    assert body["search"] == "klagefrist drei wochen"  # operators and pseudonyms removed
    assert body["vectorQueries"][0] == {
        "kind": "vector", "vector": [0.1, 0.2, 0.3, 0.4], "fields": "embedding", "k": 50,
    }  # fmt: skip
    assert body["filter"] == (
        "search.in(kind, 'decision', '|') and "
        "(kind ne 'decision' or decision_date ge 2015-01-01T00:00:00Z) and "
        "valid_to eq null"  # current statute versions only (ADR-0024)
    )
    assert body["top"] == 5


def test_filter_values_are_quoted() -> None:
    request = SearchRequest("x", filters=SearchFilters(law_keys=("o'neill",)))
    assert odata_filter(request) == "search.in(law_key, 'o''neill', '|') and valid_to eq null"
    assert simple_query("[PERSON_1]") == "*"


def test_a_date_selects_the_statute_version_in_force() -> None:
    request = SearchRequest("x", filters=SearchFilters(in_force_on=date(2015, 1, 1)))
    assert odata_filter(request) == (
        "(valid_from eq null or valid_from le 2015-01-01T00:00:00Z) and "
        "(valid_to eq null or valid_to gt 2015-01-01T00:00:00Z)"
    )


def test_index_definition() -> None:
    definition = index_definition("legal", 1536)
    fields = {f["name"]: f for f in definition["fields"]}
    assert fields["id"]["key"] is True
    assert fields["text"]["analyzer"] == "de.microsoft"
    assert fields["embedding"]["dimensions"] == 1536
    assert fields["embedding"]["retrievable"] is False
    assert fields["file_number_keys"]["type"] == "Collection(Edm.String)"
    assert definition["vectorSearch"]["algorithms"][0]["hnswParameters"]["metric"] == "cosine"


def test_needs_identity_or_key() -> None:
    with pytest.raises(ValueError, match="token provider"):
        AzureSearchIndex(ENDPOINT, "legal", 4)
