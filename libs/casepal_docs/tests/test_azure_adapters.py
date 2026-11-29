"""Defender quarantine scanner and Document Intelligence OCR (fakes; no Azure needed)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from PIL import Image

from casepal_docs.extract import (
    AzureDocumentIntelligenceOcr,
    ExtractionError,
    words_from_read_result,
)
from casepal_docs.scanner import (
    DEFENDER_CLEAN,
    DEFENDER_MALICIOUS,
    DEFENDER_RESULT_TAG,
    DefenderQuarantineScanner,
    ScanVerdict,
)


@dataclass
class FakeQuarantine:
    """Blob container in which a 'Defender' sets the result tag after ``delay`` polls."""

    result: str | None
    delay: int = 1
    blobs: dict[str, bytes] = field(default_factory=dict)
    deleted: list[str] = field(default_factory=list)
    polls: int = 0

    def put(self, container: str, name: str, data: bytes) -> None:
        assert container == "quarantine"
        self.blobs[name] = data

    def tags(self, container: str, name: str) -> dict[str, str]:
        self.polls += 1
        if self.result is None or self.polls <= self.delay:
            return {}
        return {DEFENDER_RESULT_TAG: self.result, "Malware Scanning scan time UTC": "2026-11-24"}

    def delete(self, container: str, name: str) -> None:
        self.deleted.append(name)
        self.blobs.pop(name, None)


def _scanner(fake: FakeQuarantine, timeout: float = 10) -> DefenderQuarantineScanner:
    now = {"t": 0.0}

    def sleep(seconds: float) -> None:
        now["t"] += seconds

    return DefenderQuarantineScanner(
        fake, timeout=timeout, interval=1, sleep=sleep, clock=lambda: now["t"]
    )


@pytest.mark.parametrize(
    ("result", "verdict"),
    [
        (DEFENDER_CLEAN, ScanVerdict.CLEAN),
        (DEFENDER_MALICIOUS, ScanVerdict.INFECTED),
        ("Scan failed", ScanVerdict.ERROR),
        (None, ScanVerdict.ERROR),  # no verdict before the timeout: fail closed
    ],
)
def test_defender_verdicts_and_cleanup(result: str | None, verdict: ScanVerdict) -> None:
    fake = FakeQuarantine(result)
    assert _scanner(fake).scan(b"%PDF-1.7 synthetic") is verdict
    assert fake.blobs == {}  # the plaintext never stays in quarantine
    assert len(fake.deleted) == 1


def test_defender_storage_error_fails_closed() -> None:
    class Broken(FakeQuarantine):
        def put(self, container: str, name: str, data: bytes) -> None:
            raise OSError("storage down")

    assert _scanner(Broken(DEFENDER_CLEAN)).scan(b"x") is ScanVerdict.ERROR


READ_RESULT: dict[str, Any] = {
    "status": "succeeded",
    "analyzeResult": {
        "content": "Kündigung zum 31.01.2027\nHamburg",
        "pages": [
            {
                "unit": "pixel",
                "lines": [
                    {"content": "Kündigung zum 31.01.2027", "spans": [{"offset": 0, "length": 24}]},
                    {"content": "Hamburg", "spans": [{"offset": 25, "length": 7}]},
                ],
                "words": [
                    {
                        "content": "Kündigung",
                        "polygon": [10, 20, 90, 20, 90, 40, 10, 40],
                        "span": {"offset": 0, "length": 9},
                    },
                    {
                        "content": "zum",
                        "polygon": [95, 20, 120, 20, 120, 40, 95, 40],
                        "span": {"offset": 10, "length": 3},
                    },
                    {
                        "content": "31.01.2027",
                        "polygon": [125.4, 20.2, 200.6, 20, 200.6, 40.7, 125.4, 40],
                        "span": {"offset": 14, "length": 10},
                    },
                    {
                        "content": "Hamburg",
                        "polygon": [10, 60, 80, 60, 80, 80, 10, 80],
                        "span": {"offset": 25, "length": 7},
                    },
                ],
            }
        ],
    },
}


def test_read_result_mapping() -> None:
    words = words_from_read_result(READ_RESULT)
    assert [(w.text, w.line) for w in words] == [
        ("Kündigung", 0),
        ("zum", 0),
        ("31.01.2027", 0),
        ("Hamburg", 1),
    ]
    assert words[2].box == (125, 20, 201, 41)


def test_document_intelligence_polls_until_done() -> None:
    calls: list[httpx.Request] = []
    answers = iter([{"status": "running"}, READ_RESULT])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(202, headers={"Operation-Location": "https://di.example/op/1"})
        return httpx.Response(200, json=next(answers))

    ocr = AzureDocumentIntelligenceOcr(
        "https://di.example",
        lambda: "mi-token",
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
    )
    words = ocr.ocr(Image.new("RGB", (300, 100), "white"))
    assert [w.text for w in words][-1] == "Hamburg"
    post = calls[0]
    assert post.url.path == "/documentintelligence/documentModels/prebuilt-read:analyze"
    assert post.url.params["api-version"] == "2024-11-30"
    assert post.headers["Authorization"] == "Bearer mi-token"
    assert post.headers["Content-Type"] == "image/png"
    assert len(calls) == 3


def test_document_intelligence_failure_is_an_extraction_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, headers={"Operation-Location": "https://di.example/op/1"})
        return httpx.Response(200, json={"status": "failed"})

    ocr = AzureDocumentIntelligenceOcr(
        "https://di.example",
        lambda: "t",
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
    )
    with pytest.raises(ExtractionError):
        ocr.ocr(Image.new("RGB", (10, 10), "white"))
