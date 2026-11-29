"""The intake gate: raw → vault, pseudonymise, fail closed into the review queue."""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from casepal_api.db import Base, SqlReviewQueue
from casepal_api.gate import (
    NEUTRAL_MESSAGE_KEY,
    Admitted,
    Blocked,
    GateError,
    IntakeGate,
    PseudonymiserHttpClient,
)
from casepal_core.pii import Accepted, FailClosed, Finding
from casepal_core.sealed import ReceiptKey

CASE = "case-g1"


@dataclass
class FakePseudonymiser:
    outcome: Accepted | FailClosed | Exception
    calls: int = 0

    async def pseudonymise(self, case_id: str, text: str) -> Accepted | FailClosed:
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@dataclass
class FakeRawStore:
    fail: bool = False
    stored: dict[str, str] = field(default_factory=dict)

    def store_raw_message(self, case_id: str, message_id: str, text: str) -> None:
        if self.fail:
            raise ConnectionError("vault down")
        self.stored[message_id] = text


@pytest.fixture
def review() -> SqlReviewQueue:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    return SqlReviewQueue(sessionmaker(engine, expire_on_commit=False))


async def test_accepted_becomes_verified_text(review: SqlReviewQueue, receipts: ReceiptKey) -> None:
    sealed = receipts.seal_pseudonymised("[PERSON_1] wurde gekündigt.", CASE)
    raw = FakeRawStore()
    gate = IntakeGate(
        FakePseudonymiser(Accepted(sealed.text, sealed.scope, sealed.receipt, ("[PERSON_1]",))),
        raw,
        review,
    )
    result = await gate.admit(CASE, "msg-1", "Jolanthe wurde gekündigt.")
    assert isinstance(result, Admitted)
    assert receipts.verify(result.content)
    assert raw.stored == {"msg-1": "Jolanthe wurde gekündigt."}
    assert review.open_items(CASE) == []


async def test_fail_closed_goes_to_review(review: SqlReviewQueue) -> None:
    outcome = FailClosed("residual_pii", findings=(Finding("PERSON", 4, 16, "presidio"),))
    gate = IntakeGate(FakePseudonymiser(outcome), FakeRawStore(), review)
    result = await gate.admit(CASE, "msg-2", "Ich Jolanthe …")
    assert isinstance(result, Blocked)
    assert result.message_key == NEUTRAL_MESSAGE_KEY
    (item,) = review.open_items(CASE)
    assert (item.item_type, item.item_id, item.reason) == ("message", "msg-2", "residual_pii")
    assert item.findings == [
        {"entity_type": "PERSON", "start": 4, "end": 16, "detector": "presidio"}
    ]
    assert "Jolanthe" not in repr(item.findings)


async def test_pseudonymiser_crash_fails_closed(review: SqlReviewQueue) -> None:
    gate = IntakeGate(FakePseudonymiser(RuntimeError("boom")), FakeRawStore(), review)
    result = await gate.admit(CASE, "msg-3", "Text")
    assert isinstance(result, Blocked)
    assert result.reason == "detector_unavailable"


async def test_raw_store_failure_stops_everything(
    review: SqlReviewQueue, receipts: ReceiptKey
) -> None:
    pseudo = FakePseudonymiser(FailClosed("pipeline_error"))
    gate = IntakeGate(pseudo, FakeRawStore(fail=True), review)
    with pytest.raises(GateError):
        await gate.admit(CASE, "msg-4", "Text")
    assert pseudo.calls == 0


async def test_scope_mismatch_is_rejected(review: SqlReviewQueue, receipts: ReceiptKey) -> None:
    sealed = receipts.seal_pseudonymised("text", "case-other")
    gate = IntakeGate(
        FakePseudonymiser(Accepted(sealed.text, sealed.scope, sealed.receipt)),
        FakeRawStore(),
        review,
    )
    with pytest.raises(GateError):
        await gate.admit(CASE, "msg-5", "Text")


async def test_http_client_transport_error_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    client = PseudonymiserHttpClient("http://pseudo", "tok")
    client._http = httpx.AsyncClient(
        base_url="http://pseudo", transport=httpx.MockTransport(handler)
    )
    assert await client.pseudonymise(CASE, "x") == FailClosed(
        "detector_unavailable", detector="pseudonymizer"
    )


async def test_http_client_parses_fail_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "status": "fail_closed", "reason": "residual_pii", "detector": None,
            "findings": [{"entity_type": "PERSON", "start": 1, "end": 3, "detector": "presidio"}],
        })  # fmt: skip

    client = PseudonymiserHttpClient("http://pseudo", "tok")
    client._http = httpx.AsyncClient(
        base_url="http://pseudo", transport=httpx.MockTransport(handler)
    )
    out = await client.pseudonymise(CASE, "x")
    assert isinstance(out, FailClosed)
    assert out.findings == (Finding("PERSON", 1, 3, "presidio"),)
