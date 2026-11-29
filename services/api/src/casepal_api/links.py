"""Secure client links, one-time codes and client sessions (brief §5).

* Link token: 256 random bits, delivered in the URL *fragment* (``/i#<token>``) so it never
  reaches server logs or Referer headers. Only its SHA-256 is stored.
* One active invitation per case, bound to one recipient pseudonym; expiry (default 7 days);
  revocable by the handling lawyer; single submission.
* One-time code: 6 digits, HMAC-hashed, 10 minutes, max 5 tries per code, max 3 codes per
  15 minutes, invitation locked for 30 minutes after 10 wrong codes in total.
* Session: 256-bit cookie (hash stored), 15 minutes idle, 60 minutes absolute.
* Every failure on the link path returns the same error, so a guessed token reveals nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from casepal_api.db import Case, ClientInvitation, ClientSession, OtpChallenge, Pseudonym
from casepal_api.notify import Notifier
from casepal_api.settings import ApiSettings
from casepal_core.logging import get_logger
from casepal_core.pii import EntityType, RoleLabel

_log = get_logger("links")

CHANNEL_TYPES = {"sms": EntityType.PHONE.value, "email": EntityType.EMAIL.value}


class ContactVault(Protocol):
    def reveal_contact(self, case_id: str, token: str, *, purpose: str) -> str: ...


class IntakeError(Exception):
    """``code`` is one of: link_invalid, locked, rate_limited, code_invalid, session_invalid,
    invalid_request."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class CreatedInvitation:
    invitation_id: str
    url: str  # shown to the lawyer once; never stored
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class StartedChallenge:
    challenge_id: str
    channel: str


@dataclass(frozen=True, slots=True)
class ActiveSession:
    session_id: str
    invitation_id: str
    case_id: str
    expires_at: datetime
    idle_expires_at: datetime


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _aware(dt: datetime | None) -> datetime | None:
    """SQLite drops tzinfo; everything here is UTC."""
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


class LinkService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: ApiSettings,
        vault: ContactVault,
        notifier: Notifier,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._s = settings
        self._vault = vault
        self._notifier = notifier
        self._now = now
        self._otp_key = settings.otp_key_bytes()

    # ---- lawyer side --------------------------------------------------------------------

    def create_invitation(
        self,
        case_id: str,
        staff_user_id: str,
        recipient_token: str,
        channel: str,
        destination_token: str,
        ttl_days: int | None = None,
    ) -> CreatedInvitation:
        if channel not in CHANNEL_TYPES:
            raise IntakeError("invalid_request")
        now = self._now()
        token = secrets.token_urlsafe(32)  # 256 bits
        with self._sessions.begin() as s:
            pseudonyms = {
                p.token: p for p in s.scalars(select(Pseudonym).where(Pseudonym.case_id == case_id))
            }
            recipient = pseudonyms.get(recipient_token)
            destination = pseudonyms.get(destination_token)
            if (
                recipient is None
                or recipient.entity_type != EntityType.PERSON.value
                or recipient.role_label != RoleLabel.MANDANT.value
                or destination is None
                or destination.entity_type != CHANNEL_TYPES[channel]
            ):
                raise IntakeError("invalid_request")
            # One active invitation per case: a new link revokes the previous ones.
            s.execute(
                update(ClientInvitation)
                .where(
                    ClientInvitation.case_id == case_id,
                    ClientInvitation.revoked_at.is_(None),
                    ClientInvitation.submitted_at.is_(None),
                )
                .values(revoked_at=now, revoked_by=staff_user_id)
            )
            expires = now + timedelta(days=ttl_days or self._s.link_ttl_days)
            invitation = ClientInvitation(
                case_id=case_id,
                recipient_token=recipient_token,
                otp_channel=channel,
                otp_destination_token=destination_token,
                token_hash=_sha256(token),
                expires_at=expires,
                created_by=staff_user_id,
            )
            s.add(invitation)
            case = s.get(Case, case_id)
            if case is not None and case.status == "draft":
                case.status = "invited"
            s.flush()
            invitation_id = invitation.id
        _log.info("invitation.created", case_id=case_id, invitation_id=invitation_id)
        return CreatedInvitation(
            invitation_id, f"{self._s.intake_base_url.rstrip('/')}/i#{token}", expires
        )

    def revoke(self, case_id: str, invitation_id: str, staff_user_id: str) -> None:
        with self._sessions.begin() as s:
            invitation = s.get(ClientInvitation, invitation_id)
            if invitation is None or invitation.case_id != case_id:
                raise IntakeError("invalid_request")
            if invitation.revoked_at is None:
                invitation.revoked_at = self._now()
                invitation.revoked_by = staff_user_id
            s.execute(
                update(ClientSession)
                .where(
                    ClientSession.invitation_id == invitation_id, ClientSession.ended_at.is_(None)
                )
                .values(ended_at=self._now())
            )
        _log.info("invitation.revoked", case_id=case_id, invitation_id=invitation_id)

    # ---- client side --------------------------------------------------------------------

    def _usable(self, inv: ClientInvitation | None) -> ClientInvitation:
        now = self._now()
        if (
            inv is None
            or inv.revoked_at is not None
            or inv.submitted_at is not None
            or (_aware(inv.expires_at) or now) <= now
        ):
            raise IntakeError("link_invalid")
        locked = _aware(inv.locked_until)
        if locked is not None and locked > now:
            raise IntakeError("locked")
        return inv

    def start(self, link_token: str) -> StartedChallenge:
        if not link_token or len(link_token) > 128:
            raise IntakeError("link_invalid")
        now = self._now()
        code = f"{secrets.randbelow(10**6):06d}"
        with self._sessions.begin() as s:
            inv = self._usable(
                s.scalar(
                    select(ClientInvitation).where(
                        ClientInvitation.token_hash == _sha256(link_token)
                    )
                )
            )
            window = _aware(inv.otp_window_start)
            if window is None or now - window > timedelta(minutes=self._s.otp_send_window_minutes):
                inv.otp_window_start, inv.otp_sends_in_window = now, 0
            if inv.otp_sends_in_window >= self._s.otp_max_sends:
                raise IntakeError("rate_limited")
            inv.otp_sends_in_window += 1
            # Older codes of this invitation stop working.
            s.execute(
                update(OtpChallenge)
                .where(OtpChallenge.invitation_id == inv.id, OtpChallenge.consumed_at.is_(None))
                .values(consumed_at=now)
            )
            challenge = OtpChallenge(
                invitation_id=inv.id,
                code_hash="",
                expires_at=now + timedelta(minutes=self._s.otp_ttl_minutes),
            )
            s.add(challenge)
            s.flush()
            challenge.code_hash = self._code_hash(challenge.id, code)
            case_id, channel, destination_token = (
                inv.case_id,
                inv.otp_channel,
                inv.otp_destination_token,
            )
            invitation_id, challenge_id = inv.id, challenge.id
        destination = self._vault.reveal_contact(case_id, destination_token, purpose="otp")
        self._notifier.send_otp(channel, destination, code, self._s.otp_ttl_minutes)
        _log.info("otp.sent", case_id=case_id, invitation_id=invitation_id, source=channel)
        return StartedChallenge(challenge_id, channel)

    def _code_hash(self, challenge_id: str, code: str) -> str:
        return hmac.new(
            self._otp_key, f"{challenge_id}|{code}".encode(), hashlib.sha256
        ).hexdigest()

    def verify(self, challenge_id: str, code: str) -> tuple[str, ActiveSession]:
        """Returns (cookie value, session). Wrong or expired codes raise code_invalid."""
        now = self._now()
        with self._sessions.begin() as s:
            challenge = s.get(OtpChallenge, challenge_id) if len(challenge_id) <= 36 else None
            if challenge is None or challenge.consumed_at is not None:
                raise IntakeError("code_invalid")
            inv = self._usable(s.get(ClientInvitation, challenge.invitation_id))
            expected = challenge.code_hash
            ok = (
                (_aware(challenge.expires_at) or now) > now
                and code.isdigit()
                and len(code) == 6
                and hmac.compare_digest(expected, self._code_hash(challenge.id, code))
            )
            if not ok:
                challenge.attempts += 1
                inv.failed_attempts += 1
                if challenge.attempts >= self._s.otp_max_attempts:
                    challenge.consumed_at = now
                if inv.failed_attempts >= self._s.invitation_max_failures:
                    inv.locked_until = now + timedelta(minutes=self._s.invitation_lock_minutes)
                    inv.failed_attempts = 0
                    _log.warning("invitation.locked", case_id=inv.case_id, invitation_id=inv.id)
                failed = True
            else:
                failed = False
                challenge.consumed_at = now
                inv.failed_attempts = 0
                cookie = secrets.token_urlsafe(32)
                session = ClientSession(
                    session_hash=_sha256(cookie),
                    invitation_id=inv.id,
                    case_id=inv.case_id,
                    last_seen_at=now,
                    expires_at=now + timedelta(minutes=self._s.session_absolute_minutes),
                )
                s.add(session)
                case = s.get(Case, inv.case_id)
                if case is not None and case.status in ("draft", "invited"):
                    case.status = "intake"
                s.flush()
                active = ActiveSession(
                    session.id,
                    inv.id,
                    inv.case_id,
                    session.expires_at,
                    now + timedelta(minutes=self._s.session_idle_minutes),
                )
        if failed:
            raise IntakeError("code_invalid")
        _log.info("session.started", case_id=active.case_id, invitation_id=active.invitation_id)
        return cookie, active

    def session(self, cookie: str | None) -> ActiveSession:
        if not cookie or len(cookie) > 128:
            raise IntakeError("session_invalid")
        now = self._now()
        with self._sessions.begin() as s:
            row = s.scalar(
                select(ClientSession).where(ClientSession.session_hash == _sha256(cookie))
            )
            if row is None or row.ended_at is not None:
                raise IntakeError("session_invalid")
            idle_limit = (_aware(row.last_seen_at) or now) + timedelta(
                minutes=self._s.session_idle_minutes
            )
            if (_aware(row.expires_at) or now) <= now or idle_limit <= now:
                row.ended_at = now
                raise_after = True
            else:
                raise_after = False
                inv = s.get(ClientInvitation, row.invitation_id)
                if inv is None or inv.revoked_at is not None or inv.submitted_at is not None:
                    row.ended_at = now
                    raise_after = True
                else:
                    row.last_seen_at = now
                    active = ActiveSession(
                        row.id,
                        row.invitation_id,
                        row.case_id,
                        _aware(row.expires_at) or now,
                        now + timedelta(minutes=self._s.session_idle_minutes),
                    )
        if raise_after:
            raise IntakeError("session_invalid")
        return active

    def end_session(self, cookie: str | None) -> None:
        if not cookie:
            return
        with self._sessions.begin() as s:
            s.execute(
                update(ClientSession)
                .where(
                    ClientSession.session_hash == _sha256(cookie), ClientSession.ended_at.is_(None)
                )
                .values(ended_at=self._now())
            )

    def submit(self, cookie: str | None) -> ActiveSession:
        """Single submission: the link and all its sessions stop working afterwards."""
        active = self.session(cookie)
        now = self._now()
        with self._sessions.begin() as s:
            inv = s.get(ClientInvitation, active.invitation_id)
            if inv is None or inv.submitted_at is not None:
                raise IntakeError("session_invalid")
            inv.submitted_at = now
            s.execute(
                update(ClientSession)
                .where(ClientSession.invitation_id == inv.id, ClientSession.ended_at.is_(None))
                .values(ended_at=now)
            )
            case = s.get(Case, inv.case_id)
            if case is not None:
                case.status = "submitted"
        _log.info("intake.submitted", case_id=active.case_id, invitation_id=active.invitation_id)
        return active
