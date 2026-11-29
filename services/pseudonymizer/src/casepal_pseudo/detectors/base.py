from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from casepal_core.pii import EntityType


class DetectorUnavailable(RuntimeError):
    """The detector could not run. The pipeline fails closed."""

    def __init__(self, detector: str, reason: str) -> None:
        super().__init__(f"{detector}: {reason}")
        self.detector = detector
        self.reason = reason


@dataclass(frozen=True, slots=True)
class DetectedSpan:
    start: int
    end: int
    entity_type: EntityType | None  # None = a kept category (dates, quantities)
    label: str  # the detector's native label, for findings and drift reports
    detector: str
    score: float


class Detector(Protocol):
    name: str

    def detect(self, text: str) -> list[DetectedSpan]: ...
