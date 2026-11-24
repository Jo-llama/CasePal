"""Who may see real values (ADR-0005) and the audit hook for every reveal attempt."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from casepal_core.logging import get_logger


class PrincipalKind(StrEnum):
    HANDLING_LAWYER = "handling_lawyer"
    CLIENT_SESSION = "client_session"
    ASSISTANT = "assistant"
    ADMIN = "admin"
    DOCUMENT_PIPELINE = "document_pipeline"  # service: may open originals for OCR, nothing else


# Defence in depth: whatever a policy says, only these kinds can ever see real values.
REVEAL_KINDS = frozenset({PrincipalKind.HANDLING_LAWYER, PrincipalKind.CLIENT_SESSION})


@dataclass(frozen=True, slots=True)
class Principal:
    kind: PrincipalKind
    subject_id: str


class AccessPolicy(Protocol):
    def can_reveal(self, principal: Principal, case_id: str) -> bool: ...


@dataclass
class StaticAccessPolicy:
    """Explicit case → subjects mapping. Used in tests and local dev; M8 backs this with Entra
    app roles and the case_assignment table."""

    lawyers: Mapping[str, set[str]] = field(default_factory=dict)
    client_sessions: Mapping[str, set[str]] = field(default_factory=dict)

    def can_reveal(self, principal: Principal, case_id: str) -> bool:
        if principal.kind is PrincipalKind.HANDLING_LAWYER:
            return principal.subject_id in self.lawyers.get(case_id, set())
        if principal.kind is PrincipalKind.CLIENT_SESSION:
            return principal.subject_id in self.client_sessions.get(case_id, set())
        return False


class TrustedCallerPolicy:
    """Interim (M3-M7): the api authenticates lawyers and client sessions and names the
    principal; the vault trusts that claim (the endpoint allowlist still limits which caller may
    ask). M8 replaces this with verification of the user's Entra token / a signed session claim
    inside the vault, plus case assignments."""

    def can_reveal(self, principal: Principal, case_id: str) -> bool:
        return principal.kind in REVEAL_KINDS


@dataclass(frozen=True, slots=True)
class AuditEvent:
    action: str  # reveal | read_raw_message | shred_case
    outcome: str  # allowed | denied
    case_id: str
    actor_kind: str
    actor_id: str
    tokens: tuple[str, ...] = ()


class AuditSink(Protocol):
    def record(self, event: AuditEvent) -> None: ...


@dataclass
class InMemoryAuditSink:
    events: list[AuditEvent] = field(default_factory=list)

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


class LogAuditSink:
    """Interim sink until the append-only audit table (M8): IDs and pseudonyms only."""

    def __init__(self) -> None:
        self._log = get_logger("audit")

    def record(self, event: AuditEvent) -> None:
        self._log.info(
            "audit." + event.action,
            case_id=event.case_id,
            status=event.outcome,
            source=event.actor_kind,
            pseudonyms=list(event.tokens),
        )
