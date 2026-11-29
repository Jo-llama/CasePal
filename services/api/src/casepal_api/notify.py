"""One-time code delivery over the second channel (SMS or e-mail).

The message contains only the code and its validity — no case information, no names.
"""

from __future__ import annotations

import re
import smtplib
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any, Protocol

OTP_TEXT_DE = "Ihr CasePal-Zugangscode lautet {code}. Er ist {minutes} Minuten gültig."


class Notifier(Protocol):
    def send_otp(self, channel: str, destination: str, code: str, minutes: int) -> None: ...


@dataclass
class InMemoryNotifier:
    """Tests: records what would be sent."""

    sent: list[tuple[str, str, str]] = field(default_factory=list)

    def send_otp(self, channel: str, destination: str, code: str, minutes: int) -> None:
        self.sent.append((channel, destination, code))


class OutboxDevNotifier:
    """Local only, without Mailpit: writes each message as a JSON file into a directory."""

    def __init__(self, directory: str) -> None:
        from pathlib import Path

        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)

    def send_otp(self, channel: str, destination: str, code: str, minutes: int) -> None:
        import json
        import uuid

        (self._dir / f"{uuid.uuid4().hex}.json").write_text(
            json.dumps(
                {
                    "channel": channel,
                    "to": destination,
                    "text": OTP_TEXT_DE.format(code=code, minutes=minutes),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )


class SmtpDevNotifier:
    """Local only: sends both channels to Mailpit. SMS appear as mail to sms-<digits>@sms.local."""

    def __init__(self, host: str, port: int, sender: str) -> None:
        self._host, self._port, self._sender = host, port, sender

    def send_otp(self, channel: str, destination: str, code: str, minutes: int) -> None:
        msg = EmailMessage()
        msg["From"] = self._sender
        if channel == "sms":
            digits = "".join(c for c in destination if c.isdigit())
            msg["To"] = f"sms-{digits}@sms.local"
        else:
            msg["To"] = destination
        msg["Subject"] = "Ihr Zugangscode"
        msg.set_content(OTP_TEXT_DE.format(code=code, minutes=minutes))
        with smtplib.SMTP(self._host, self._port, timeout=10) as smtp:
            smtp.send_message(msg)


def e164(number: str) -> str:
    """'+49 151 98765432' / '0151 98765432' → '+4915198765432' (German default)."""
    digits = re.sub(r"[^\d+]", "", number)
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    elif digits.startswith("0"):
        digits = "+49" + digits[1:]
    if not re.fullmatch(r"\+\d{8,15}", digits):
        raise ValueError("invalid phone number")
    return digits


class AcsNotifier:
    """Azure Communication Services (ADR-0023): e-mail and SMS with the managed identity.

    Only the code and its validity are sent — no names, no case information.
    """

    SCOPE = "https://communication.azure.com/.default"

    def __init__(
        self,
        endpoint: str,
        token: Callable[[], str],
        *,
        email_sender: str,
        sms_sender: str,
        transport: Any = None,
    ) -> None:
        import httpx

        self._endpoint = endpoint.rstrip("/")
        self._token = token
        self._email_sender = email_sender
        self._sms_sender = sms_sender
        self._http = httpx.Client(transport=transport, timeout=30.0)

    def send_otp(self, channel: str, destination: str, code: str, minutes: int) -> None:
        text = OTP_TEXT_DE.format(code=code, minutes=minutes)
        headers = {"Authorization": f"Bearer {self._token()}"}
        if channel == "email":
            response = self._http.post(
                f"{self._endpoint}/emails:send",
                params={"api-version": "2023-03-31"},
                headers=headers,
                json={
                    "senderAddress": self._email_sender,
                    "recipients": {"to": [{"address": destination}]},
                    "content": {"subject": "Ihr CasePal-Zugangscode", "plainText": text},
                    "userEngagementTrackingDisabled": True,
                },
            )
        elif channel == "sms":
            response = self._http.post(
                f"{self._endpoint}/sms",
                params={"api-version": "2021-03-07"},
                headers=headers,
                json={
                    "from": self._sms_sender,
                    "smsRecipients": [{"to": e164(destination)}],
                    "message": text,
                    "smsSendOptions": {"enableDeliveryReport": False},
                },
            )
        else:
            raise ValueError("unknown channel")
        if response.status_code >= 400:
            raise NotificationFailed(f"acs_http_{response.status_code}")
        if channel == "sms":
            results = response.json().get("value") or [{}]
            if not results[0].get("successful", False):
                raise NotificationFailed("acs_sms_rejected")


class NotificationFailed(RuntimeError):
    pass
