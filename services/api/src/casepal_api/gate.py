"""The intake gate: the only way a client message becomes model input (brief §2).

raw text ──► vault (encrypted, for the lawyer and the review queue)
         └─► pseudonymiser ──► Accepted  → VerifiedPseudonymisedText (may go to the LLM)
                            └─► FailClosed → review queue + neutral message (no LLM call)
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from casepal_core.logging import get_logger
from casepal_core.pii import Accepted, FailClosed, Finding
from casepal_core.sealed import VerifiedPseudonymisedText

_log = get_logger("gate")

NEUTRAL_MESSAGE_KEY = "intake.message_under_review"


class PseudonymiserPort(Protocol):
    async def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed: ...


class RawMessageStore(Protocol):
    def store_raw_message(self, case_id: str, message_id: str, text: str) -> None: ...


class ReviewQueue(Protocol):
    def enqueue(
        self,
        case_id: str,
        item_type: str,
        item_id: str,
        reason: str,
        detector: str | None,
        findings: Sequence[Finding],
    ) -> str: ...


@dataclass(frozen=True, slots=True)
class Admitted:
    content: VerifiedPseudonymisedText
    tokens: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Blocked:
    review_item_id: str
    reason: str
    message_key: str = NEUTRAL_MESSAGE_KEY


class GateError(RuntimeError):
    """The raw message could not be stored; the client must retry. Nothing was sent anywhere."""


class IntakeGate:
    def __init__(
        self, pseudonymiser: PseudonymiserPort, raw_store: RawMessageStore, review: ReviewQueue
    ) -> None:
        self._pseudonymiser = pseudonymiser
        self._raw = raw_store
        self._review = review

    async def admit(self, case_id: str, message_id: str, text: str) -> Admitted | Blocked:
        try:
            await asyncio.to_thread(self._raw.store_raw_message, case_id, message_id, text)
        except Exception as exc:
            _log.error("gate.raw_store_failed", case_id=case_id, message_id=message_id,
                       error_type=type(exc).__name__.lower())  # fmt: skip
            raise GateError("raw_store_failed") from None

        try:
            outcome = await self._pseudonymiser.pseudonymise(case_id, text)
        except Exception as exc:
            _log.error("gate.pseudonymiser_failed", case_id=case_id, message_id=message_id,
                       error_type=type(exc).__name__.lower())  # fmt: skip
            outcome = FailClosed("detector_unavailable", detector="pseudonymizer")

        if isinstance(outcome, FailClosed):
            item_id = await asyncio.to_thread(
                self._review.enqueue,
                case_id,
                "message",
                message_id,
                outcome.reason,
                outcome.detector,
                outcome.findings,
            )
            _log.warning("gate.blocked", case_id=case_id, message_id=message_id,
                         review_item_id=item_id, reason=outcome.reason)  # fmt: skip
            return Blocked(item_id, outcome.reason)

        content = VerifiedPseudonymisedText(outcome.text, outcome.scope, outcome.receipt)
        if content.scope != case_id:
            raise GateError("scope_mismatch")
        return Admitted(content, outcome.tokens)


class PseudonymiserHttpClient:
    """Async client for the pseudonymiser service. Transport errors fail closed."""

    def __init__(self, base_url: str, token: str, *, timeout: float = 30.0) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=timeout
        )

    def __repr__(self) -> str:
        return "PseudonymiserHttpClient(***)"

    async def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed:
        try:
            response = await self._http.post(
                f"/v1/cases/{case_id}/pseudonymise", json={"text": text}
            )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError):
            return FailClosed("detector_unavailable", detector="pseudonymizer")
        if data.get("status") == "accepted":
            return Accepted(
                text=data["text"],
                scope=data["scope"],
                receipt=data["receipt"],
                tokens=tuple(data.get("tokens", [])),
                generalisations=tuple(data.get("generalisations", [])),
                redactions=tuple((int(a), int(b)) for a, b in data.get("redactions", [])),
            )
        return FailClosed(
            reason=str(data.get("reason", "pipeline_error")),
            detector=data.get("detector"),
            findings=tuple(
                Finding(str(f["entity_type"]), int(f["start"]), int(f["end"]), str(f["detector"]))
                for f in data.get("findings", [])
            ),
        )
