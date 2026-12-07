"""Azure AI Search backend (REST, api-version 2024-07-01): hybrid BM25 + vector query.

Azure fuses the keyword and vector lists with RRF itself, so per-list ranks are not reported
(``Hit.keyword_rank`` / ``vector_rank`` are None). German text uses the ``de.microsoft`` analyser.
Auth: managed identity (Entra token for ``https://search.azure.com/.default``) when deployed; an
admin key only for local experiments (refused in deployed environments by ``LegalSettings``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from typing import Any

import httpx

from casepal_legal.index.base import CANDIDATES, Hit, SearchRequest, check_vector
from casepal_legal.model import DATE_FIELDS, IndexedChunk
from casepal_legal.text import tokens

API_VERSION = "2024-07-01"
BATCH = 200
_DE = "de.microsoft"

_STRING_FIELDS = [
    "doc_key",
    "source",
    "kind",
    "title",
    "citation",
    "locator",
    "text",
    "url",
    "licence",
    "area",
    "content_hash",
    "heading",
    "law",
    "law_key",
    "section",
    "section_key",
    "paragraph",
    "eli",
    "ecli",
    "court",
    "decision_type",
    "version_note",
    "attribution",
]
_COLLECTIONS = ("file_numbers", "file_number_keys", "norms")
_DATES = DATE_FIELDS
_SELECT = ",".join(["id", *_STRING_FIELDS, *_COLLECTIONS, *_DATES])

TokenProvider = Callable[[], Awaitable[str]]


def index_definition(name: str, dim: int) -> dict[str, Any]:
    searchable = {"citation", "heading", "text", "title"}
    filterable = {
        "doc_key", "source", "kind", "area", "law_key", "section_key", "ecli", "ecli_key", "court",
    }  # fmt: skip
    fields: list[dict[str, Any]] = [
        {"name": "id", "type": "Edm.String", "key": True, "filterable": True},
        {"name": "ecli_key", "type": "Edm.String", "filterable": True, "retrievable": False},
    ]
    for field in _STRING_FIELDS:
        spec: dict[str, Any] = {"name": field, "type": "Edm.String"}
        if field in searchable:
            spec |= {"searchable": True, "analyzer": _DE}
        else:
            spec["searchable"] = False
        spec["filterable"] = field in filterable
        fields.append(spec)
    for field in _COLLECTIONS:
        fields.append(
            {
                "name": field,
                "type": "Collection(Edm.String)",
                "filterable": True,
                "searchable": False,
            }
        )
    for field in _DATES:
        fields.append(
            {"name": field, "type": "Edm.DateTimeOffset", "filterable": True, "sortable": True}
        )
    fields.append(
        {
            "name": "embedding",
            "type": "Collection(Edm.Single)",
            "searchable": True,
            "retrievable": False,
            "dimensions": dim,
            "vectorSearchProfile": "hnsw-cosine",
        }
    )
    return {
        "name": name,
        "fields": fields,
        "vectorSearch": {
            "algorithms": [
                {"name": "hnsw", "kind": "hnsw", "hnswParameters": {"metric": "cosine"}}
            ],
            "profiles": [{"name": "hnsw-cosine", "algorithm": "hnsw"}],
        },
    }


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _in(field: str, values: Sequence[str]) -> str:
    joined = "|".join(v.replace("|", "") for v in values)
    return f"search.in({field}, {_quote(joined)}, '|')"


def odata_filter(request: SearchRequest) -> str | None:
    f = request.filters
    clauses: list[str] = []
    for field, values in (
        ("kind", f.kinds),
        ("source", f.sources),
        ("area", f.areas),
        ("law_key", f.law_keys),
    ):
        if values:
            clauses.append(_in(field, values))
    if f.decided_from:
        clauses.append(
            f"(kind ne 'decision' or decision_date ge {f.decided_from.isoformat()}T00:00:00Z)"
        )
    clauses.append(in_force_filter(f.in_force_on))
    return " and ".join(clauses)


def in_force_filter(on: date | None) -> str:
    if on is None:
        return "valid_to eq null"
    day = f"{on.isoformat()}T00:00:00Z"
    return (
        f"(valid_from eq null or valid_from le {day}) and (valid_to eq null or valid_to gt {day})"
    )


def simple_query(text: str) -> str:
    """Words only: the simple syntax treats + - | " * ( ) as operators."""
    words = list(dict.fromkeys(tokens(text)))
    return " ".join(words[:64]) or "*"


def _document(chunk: IndexedChunk) -> dict[str, Any]:
    doc: dict[str, Any] = {"@search.action": "mergeOrUpload", "id": chunk.id}
    for field in _STRING_FIELDS:
        doc[field] = getattr(chunk, field)
    for field in _COLLECTIONS:
        doc[field] = list(getattr(chunk, field))
    for field in _DATES:
        value: date | None = getattr(chunk, field)
        doc[field] = f"{value.isoformat()}T00:00:00Z" if value else None
    doc["ecli_key"] = chunk.ecli.casefold() if chunk.ecli else None
    doc["embedding"] = list(chunk.embedding) if chunk.embedding is not None else []
    return doc


def _chunk(doc: dict[str, Any]) -> IndexedChunk:
    data: dict[str, Any] = {"id": doc["id"]}
    for field in _STRING_FIELDS:
        data[field] = doc.get(field)
    for field in _COLLECTIONS:
        data[field] = tuple(doc.get(field) or ())
    for field in _DATES:
        raw = doc.get(field)
        data[field] = date.fromisoformat(str(raw)[:10]) if raw else None
    return IndexedChunk(**data)


class AzureSearchIndex:
    name = "azure_ai_search"

    def __init__(
        self,
        endpoint: str,
        index_name: str,
        dim: int,
        *,
        api_key: str | None = None,
        token_provider: TokenProvider | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key and token_provider is None:
            raise ValueError("Azure AI Search needs a token provider (or a local api key)")
        self._index = index_name
        self._dim = dim
        self._api_key = api_key
        self._token = token_provider
        self._client = httpx.AsyncClient(
            base_url=endpoint.rstrip("/"), transport=transport, timeout=30.0
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _headers(self) -> dict[str, str]:
        if self._api_key:
            return {"api-key": self._api_key}
        if self._token is None:  # pragma: no cover - the constructor requires one of both
            raise RuntimeError("no credentials")
        return {"Authorization": f"Bearer {await self._token()}"}

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        response = await self._client.request(
            method,
            path,
            params={"api-version": API_VERSION},
            json=body,
            headers=await self._headers(),
        )
        if response.status_code >= 400:
            raise RuntimeError(f"azure_search_http_{response.status_code}")
        return response.json() if response.content else None

    async def _query(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        data = await self._call("POST", f"/indexes/{self._index}/docs/search", body)
        return list(data.get("value") or [])

    async def _all(self, odata: str, select: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            page = await self._query(
                {"search": "*", "filter": odata, "select": select, "top": 1000, "skip": len(out)}
            )
            out.extend(page)
            if len(page) < 1000:
                return out

    async def ensure(self) -> None:
        await self._call("PUT", f"/indexes/{self._index}", index_definition(self._index, self._dim))

    async def chunk_hashes(self, doc_key: str) -> dict[str, str]:
        rows = await self._all(f"doc_key eq {_quote(doc_key)}", "id,content_hash")
        return {r["id"]: r["content_hash"] for r in rows}

    async def upsert(self, chunks: Sequence[IndexedChunk]) -> None:
        for chunk in chunks:
            check_vector(chunk.embedding, self._dim)
        for i in range(0, len(chunks), BATCH):
            batch = [_document(c) for c in chunks[i : i + BATCH]]
            await self._call("POST", f"/indexes/{self._index}/docs/index", {"value": batch})

    async def delete(self, chunk_ids: Sequence[str]) -> None:
        ids = list(chunk_ids)
        for i in range(0, len(ids), BATCH):
            batch = [{"@search.action": "delete", "id": cid} for cid in ids[i : i + BATCH]]
            await self._call("POST", f"/indexes/{self._index}/docs/index", {"value": batch})

    async def search(self, request: SearchRequest) -> list[Hit]:
        check_vector(request.vector, self._dim)
        body: dict[str, Any] = {
            "search": simple_query(request.text),
            "searchMode": "any",
            "queryType": "simple",
            "searchFields": "citation,heading,text,title",
            "select": _SELECT,
            "top": request.top_k,
        }
        odata = odata_filter(request)
        if odata:
            body["filter"] = odata
        if request.vector is not None:
            body["vectorQueries"] = [
                {
                    "kind": "vector",
                    "vector": list(request.vector),
                    "fields": "embedding",
                    "k": CANDIDATES,
                }
            ]
        if body["search"] == "*" and request.vector is None:
            return []
        return [Hit(_chunk(d), float(d.get("@search.score", 0.0))) for d in await self._query(body)]

    async def get(self, chunk_ids: Sequence[str]) -> list[IndexedChunk]:
        if not chunk_ids:
            return []
        rows = await self._all(_in("id", chunk_ids), _SELECT)
        found = {r["id"]: _chunk(r) for r in rows}
        return [found[c] for c in chunk_ids if c in found]

    async def norm(
        self, law_key: str, section_key: str, *, on: date | None = None
    ) -> list[IndexedChunk]:
        rows = await self._all(
            f"law_key eq {_quote(law_key)} and section_key eq {_quote(section_key)}"
            f" and {in_force_filter(on)}",
            _SELECT,
        )
        return sorted((_chunk(r) for r in rows), key=lambda c: c.locator)

    async def decisions(
        self, *, file_number_key: str | None = None, ecli: str | None = None
    ) -> list[IndexedChunk]:
        clauses = []
        if file_number_key:
            clauses.append(f"file_number_keys/any(f: f eq {_quote(file_number_key)})")
        if ecli:
            clauses.append(f"ecli_key eq {_quote(ecli.casefold())}")
        if not clauses:
            return []
        rows = await self._all(f"kind eq 'decision' and ({' or '.join(clauses)})", _SELECT)
        return sorted((_chunk(r) for r in rows), key=lambda c: (c.doc_key, c.locator))

    async def counts(self) -> dict[str, int]:
        data = await self._call(
            "POST",
            f"/indexes/{self._index}/docs/search",
            {"search": "*", "facets": ["source,count:20"], "top": 0},
        )
        facets = (data.get("@search.facets") or {}).get("source") or []
        return {f["value"]: int(f["count"]) for f in facets}
