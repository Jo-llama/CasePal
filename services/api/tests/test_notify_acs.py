"""Azure Communication Services notifier: request shapes, phone normalisation, failures."""

from __future__ import annotations

import json

import httpx
import pytest

from casepal_api.notify import AcsNotifier, NotificationFailed, e164


def _notifier(handler) -> AcsNotifier:  # type: ignore[no-untyped-def]
    return AcsNotifier(
        "https://acs.example.communication.azure.com",
        lambda: "mi-token",
        email_sender="DoNotReply@kanzlei.example",
        sms_sender="+4930123456",
        transport=httpx.MockTransport(handler),
    )


def test_email_contains_only_the_code() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202, json={"id": "op-1", "status": "Running"})

    _notifier(handler).send_otp("email", "jolanthe@example.org", "123456", 10)
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/emails:send"
    assert seen[0].headers["Authorization"] == "Bearer mi-token"
    assert body["recipients"] == {"to": [{"address": "jolanthe@example.org"}]}
    assert body["content"]["subject"] == "Ihr CasePal-Zugangscode"
    assert (
        body["content"]["plainText"]
        == "Ihr CasePal-Zugangscode lautet 123456. Er ist 10 Minuten gültig."
    )
    assert body["userEngagementTrackingDisabled"] is True


def test_sms_normalises_the_number() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(202, json={"value": [{"to": "+4915198765432", "successful": True}]})

    _notifier(handler).send_otp("sms", "0151 98765432", "654321", 10)
    assert seen[0]["smsRecipients"] == [{"to": "+4915198765432"}]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+49 151 98765432", "+4915198765432"),
        ("0049 151 98765432", "+4915198765432"),
        ("0151-98765432", "+4915198765432"),
    ],
)
def test_e164(raw: str, expected: str) -> None:
    assert e164(raw) == expected


def test_failures_raise() -> None:
    with pytest.raises(NotificationFailed):
        _notifier(lambda r: httpx.Response(403)).send_otp("email", "a@example.org", "1", 10)
    with pytest.raises(NotificationFailed):
        _notifier(lambda r: httpx.Response(202, json={"value": [{"successful": False}]})).send_otp(
            "sms", "+4915198765432", "1", 10
        )
    with pytest.raises(ValueError, match="phone"):
        e164("abc")
