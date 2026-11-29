"""Who may see real values (ADR-0005, ADR-0022) and the audit hook for every attempt.

Since M8 the vault verifies staff tokens itself (``VerifiedStaffPolicy``):
* handling lawyer: the api forwards the user's bearer token as ``proof``; the vault verifies it
  (signature, tenant, audience, role ``HandlingLawyer``, ``oid`` = principal) and requires that
  the case is bound to exactly this lawyer (``case_owner``, bound at case creation).
* DMS integration: app-only token with role ``Export.Read``; may open released export packages
  only, never reveal tokens.
* client session and document pipeline: authenticated by the api (session cookie, service) — the
  vault trusts the api for these kinds, limited by the endpoint allowlist.
A compromised api can therefore not reveal staff-side real values without a lawyer's token.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from casepal_core.audit import AuditEntry, SqlAuditLog
from casepal_core.logging import get_logger
from casepal_core.staff_tokens import (
    StaffRole,
    TokenInvalid,
    TokenVerifier,
    VerifiedToken,
    verify_app,
    verify_user,
)


class PrincipalKind(StrEnum):
    HANDLING_LAWYER = "handling_lawyer"
    CLIENT_SESSION = "client_session"
    ASSISTANT = "assistant"
    ADMIN = "admin"
    DOCUMENT_PIPELINE = "document_pipeline"  # service: may open originals for OCR, nothing else
    EXPORT_INTEGRATION = "export_integration"  # DMS: may open released export packages only


# Defence in depth: whatever a policy says, only these kinds can ever see real values.
REVEAL_KINDS = frozenset({PrincipalKind.HANDLING_LAWYER, PrincipalKind.CLIENT_SESSION})


@dataclass(frozen=True, slots=True)
class Principal:
    kind: PrincipalKind
    subject_id: str
    proof: str | None = field(default=None, repr=False, compare=False)  # bearer token


class AccessPolicy(Protocol):
    def can_reveal(self, principal: Principal, case_id: str, owner: str | None) -> bool: ...

    def can_bind_owner(self, principal: Principal) -> bool: ...

    def can_open_export(self, principal: Principal) -> bool: ...


@dataclass
class StaticAccessPolicy:
    """Explicit case → subjects mapping (unit tests of the store)."""

    lawyers: Mapping[str, set[str]] = field(default_factory=dict)
    client_sessions: Mapping[str, set[str]] = field(default_factory=dict)

    def can_reveal(self, principal: Principal, case_id: str, owner: str | None) -> bool:
        if principal.kind is PrincipalKind.HANDLING_LAWYER:
            return principal.subject_id in self.lawyers.get(case_id, set())
        if principal.kind is PrincipalKind.CLIENT_SESSION:
            return principal.subject_id in self.client_sessions.get(case_id, set())
        return False

    def can_bind_owner(self, principal: Principal) -> bool:
        return principal.kind is PrincipalKind.HANDLING_LAWYER

    def can_open_export(self, principal: Principal) -> bool:
        return False


class TrustedCallerPolicy:
    """Tests that exercise other parts with an in-process vault: trusts the named principal
    (still requires the owner binding for lawyers). Never used by the vault service."""

    def can_reveal(self, principal: Principal, case_id: str, owner: str | None) -> bool:
        if principal.kind is PrincipalKind.HANDLING_LAWYER:
            return owner is None or owner == principal.subject_id
        return principal.kind in REVEAL_KINDS

    def can_bind_owner(self, principal: Principal) -> bool:
        return principal.kind is PrincipalKind.HANDLING_LAWYER

    def can_open_export(self, principal: Principal) -> bool:
        return principal.kind is PrincipalKind.EXPORT_INTEGRATION


class VerifiedStaffPolicy:
    def __init__(self, verifier: TokenVerifier) -> None:
        self._verifier = verifier

    def _lawyer(self, principal: Principal) -> VerifiedToken | None:
        if principal.kind is not PrincipalKind.HANDLING_LAWYER or not principal.proof:
            return None
        try:
            token = verify_user(self._verifier, principal.proof)
        except TokenInvalid:
            return None
        if token.oid != principal.subject_id or StaffRole.HANDLING_LAWYER not in token.roles:
            return None
        return token

    def can_reveal(self, principal: Principal, case_id: str, owner: str | None) -> bool:
        if principal.kind is PrincipalKind.CLIENT_SESSION:
            return True  # api-authenticated session of this case (endpoint allowlist)
        lawyer = self._lawyer(principal)
        return lawyer is not None and owner is not None and owner == lawyer.oid

    def can_bind_owner(self, principal: Principal) -> bool:
        return self._lawyer(principal) is not None

    def can_open_export(self, principal: Principal) -> bool:
        if principal.kind is not PrincipalKind.EXPORT_INTEGRATION or not principal.proof:
            return False
        try:
            token = verify_app(self._verifier, principal.proof)
        except TokenInvalid:
            return False
        return token.oid == principal.subject_id and StaffRole.EXPORT_READ in token.roles


class DenyAllVerifier:
    """No staff token configuration: every lawyer token is refused."""

    def verify(self, token: str) -> VerifiedToken:
        raise TokenInvalid("not_configured")


@dataclass(frozen=True, slots=True)
class AuditEvent:
    action: str  # reveal | read_raw_message | open_original | open_export | owner.bind | shred_case
    outcome: str  # allowed | denied
    case_id: str
    actor_kind: str
    actor_id: str
    tokens: tuple[str, ...] = ()
    target_type: str | None = None
    target_id: str | None = None


class AuditSink(Protocol):
    def record(self, event: AuditEvent) -> None: ...


@dataclass
class InMemoryAuditSink:
    events: list[AuditEvent] = field(default_factory=list)

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


class SqlAuditSink:
    """Append-only, hash-chained ``audit_event`` table of the vault database (ADR-0013)."""

    def __init__(self, log: SqlAuditLog) -> None:
        self.log = log

    def record(self, event: AuditEvent) -> None:
        self.log.append(
            AuditEntry(
                action=event.action,
                outcome=event.outcome,
                actor_kind=event.actor_kind,
                actor_id=event.actor_id,
                case_id=event.case_id,
                target_type=event.target_type,
                target_id=event.target_id,
                details={"tokens": list(event.tokens)} if event.tokens else {},
            )
        )


class LogAuditSink:
    """Fallback for ad-hoc runs without a database: IDs and pseudonyms only."""

    def __init__(self) -> None:
        self._log = get_logger("audit")

    def record(self, event: AuditEvent) -> None:
        self._log.info(
            "audit." + event.action.replace(".", "_"),
            case_id=event.case_id,
            status=event.outcome,
            source=event.actor_kind,
            pseudonyms=list(event.tokens),
        )
