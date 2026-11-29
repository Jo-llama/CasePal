"""Azure AI Language PII detector (required when deployed) and its CI replay (ADR-0003)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from casepal_core.pii import EntityType
from casepal_pseudo.detectors.base import DetectedSpan, DetectorUnavailable

# Azure category → CasePal type; None = kept (dates, quantities are legally relevant facts).
CATEGORY_MAP: dict[str, EntityType | None] = {
    "Person": EntityType.PERSON,
    "PersonType": None,  # "Arbeitgeber", "Chef" — role words, not identities
    "Organization": EntityType.ORGANISATION,
    "Address": EntityType.ADDRESS,
    "Email": EntityType.EMAIL,
    "PhoneNumber": EntityType.PHONE,
    "URL": EntityType.DOMAIN,
    "IPAddress": EntityType.OTHER_ID,
    "InternationalBankingAccountNumber": EntityType.IBAN,
    "DETaxIdentificationNumber": EntityType.STEUER_ID,
    "DESocialSecurityNumber": EntityType.SV_NUMMER,
    "DateTime": None,
    "Date": None,
    "Quantity": None,
    "Age": None,
    "Number": None,
    "Currency": None,
    "Percentage": None,
}
_MAX_CHARS = 5000  # Azure limit is 5120 characters per document


def _map(category: str) -> EntityType | None:
    # Unknown categories (passport numbers, licences, …) are replaced, never kept.
    return CATEGORY_MAP.get(category, EntityType.OTHER_ID)


def _chunks(text: str) -> list[tuple[int, str]]:
    chunks: list[tuple[int, str]] = []
    start = 0
    while start < len(text):
        end = min(start + _MAX_CHARS, len(text))
        if end < len(text):
            cut = text.rfind(" ", start, end)
            if cut > start + _MAX_CHARS // 2:
                end = cut
        chunks.append((start, text[start:end]))
        start = end
    return chunks


class AzureLanguageDetector:
    name = "azure_language"

    def __init__(self, endpoint: str) -> None:
        from azure.ai.textanalytics import TextAnalyticsClient
        from azure.identity import DefaultAzureCredential

        self._client = TextAnalyticsClient(endpoint=endpoint, credential=DefaultAzureCredential())

    def raw_entities(self, text: str) -> list[dict[str, Any]]:
        """Native results (category, text, offset) — used by detect() and the drift check."""
        out: list[dict[str, Any]] = []
        try:
            for base, chunk in _chunks(text):
                (doc,) = self._client.recognize_pii_entities([chunk], language="de")
                if doc.is_error:
                    raise DetectorUnavailable(self.name, "document_error")
                for e in doc.entities:
                    out.append(
                        {
                            "category": e.category,
                            "text": e.text,
                            "offset": base + e.offset,
                            "length": e.length,
                            "score": e.confidence_score,
                        }
                    )
        except DetectorUnavailable:
            raise
        except Exception as exc:
            raise DetectorUnavailable(self.name, type(exc).__name__) from None
        return out

    def detect(self, text: str) -> list[DetectedSpan]:
        return [
            DetectedSpan(
                e["offset"],
                e["offset"] + e["length"],
                _map(e["category"]),
                e["category"],
                self.name,
                float(e["score"]),
            )
            for e in self.raw_entities(text)
        ]


@dataclass(frozen=True, slots=True)
class RecordedEntity:
    category: str
    text: str


class AzureReplayDetector:
    """Stand-in for Azure in CI: replays recorded Azure entities for the synthetic corpus.

    Recorded entity strings are located in any input text, so the detector also works on
    pipeline intermediates (e.g. the second scan, where replaced entities are simply absent).
    ``available=False`` simulates an outage to test the fail-closed path. The nightly workflow
    compares the recording against the real endpoint (tools/azure_drift.py).
    """

    name = "azure_language"

    def __init__(self, recording: Path, *, available: bool = True) -> None:
        data = json.loads(recording.read_text(encoding="utf-8"))
        self.source: str = data.get("source", "unknown")
        self.entities = sorted(
            {
                RecordedEntity(e["category"], e["text"])
                for doc in data["documents"]
                for e in doc["entities"]
            },
            key=lambda e: -len(e.text),
        )
        self.available = available

    def detect(self, text: str) -> list[DetectedSpan]:
        if not self.available:
            raise DetectorUnavailable(self.name, "simulated_outage")
        spans: list[DetectedSpan] = []
        for e in self.entities:
            for m in re.finditer(re.escape(e.text), text):
                spans.append(
                    DetectedSpan(m.start(), m.end(), _map(e.category), e.category, self.name, 0.9)
                )
        return spans
