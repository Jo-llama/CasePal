"""One-time code delivery over the second channel (SMS or e-mail).

The message contains only the code and its validity — no case information, no names.
"""

from __future__ import annotations

import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol

OTP_TEXT_DE = "Ihr casepal-Zugangscode lautet {code}. Er ist {minutes} Minuten gültig."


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
