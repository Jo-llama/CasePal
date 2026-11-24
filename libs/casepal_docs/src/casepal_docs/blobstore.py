"""Blob storage: Azure Blob (Azurite locally) behind a small interface."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import Protocol

CONTAINERS = ("originals", "redacted", "exports", "audit")


class BlobNotFound(LookupError):
    pass


class BlobStore(Protocol):
    def put(self, container: str, name: str, data: bytes) -> None: ...

    def get(self, container: str, name: str) -> bytes: ...

    def delete(self, container: str, name: str) -> None: ...


@dataclass
class InMemoryBlobStore:
    blobs: dict[tuple[str, str], bytes] = field(default_factory=dict)

    def put(self, container: str, name: str, data: bytes) -> None:
        self.blobs[(container, name)] = data

    def get(self, container: str, name: str) -> bytes:
        try:
            return self.blobs[(container, name)]
        except KeyError:
            raise BlobNotFound(name) from None

    def delete(self, container: str, name: str) -> None:
        self.blobs.pop((container, name), None)


class AzureBlobStore:
    """Connection string locally (Azurite); account URL + managed identity when deployed."""

    def __init__(self, *, connection_string: str = "", account_url: str = "") -> None:
        from azure.storage.blob import BlobServiceClient

        if connection_string:
            self._client = BlobServiceClient.from_connection_string(connection_string)
        else:
            from azure.identity import DefaultAzureCredential

            self._client = BlobServiceClient(account_url, credential=DefaultAzureCredential())

    def ensure_containers(self) -> None:
        from azure.core.exceptions import ResourceExistsError

        for name in CONTAINERS:
            with contextlib.suppress(ResourceExistsError):
                self._client.create_container(name)

    def put(self, container: str, name: str, data: bytes) -> None:
        self._client.get_blob_client(container, name).upload_blob(data, overwrite=True)

    def get(self, container: str, name: str) -> bytes:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return bytes(self._client.get_blob_client(container, name).download_blob().readall())
        except ResourceNotFoundError:
            raise BlobNotFound(name) from None

    def delete(self, container: str, name: str) -> None:
        from azure.core.exceptions import ResourceNotFoundError

        with contextlib.suppress(ResourceNotFoundError):
            self._client.get_blob_client(container, name).delete_blob()
