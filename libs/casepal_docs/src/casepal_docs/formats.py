"""Accepted upload formats, detected from content (never from the file name or client type)."""

from __future__ import annotations

from enum import StrEnum

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 30


class DocKind(StrEnum):
    PDF = "pdf"
    PNG = "png"
    JPEG = "jpeg"


def sniff(data: bytes) -> DocKind | None:
    if data.startswith(b"%PDF-"):
        return DocKind.PDF
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return DocKind.PNG
    if data.startswith(b"\xff\xd8\xff"):
        return DocKind.JPEG
    return None
