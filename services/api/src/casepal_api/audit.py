"""App-side audit log (ADR-0013): staff actions, exports, retention. IDs and pseudonyms only.

The vault writes its own chain (reveals, opened originals/exports, owner binding, shredding);
staff views merge both by time.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from casepal_api.auth import StaffPrincipal, StaffRole
from casepal_core.audit import AuditEntry, SqlAuditLog
from casepal_docs.blobstore import BlobStore

AUDIT_CONTAINER = "audit"


def blob_mirror(blobs: BlobStore, prefix: str = "app") -> Any:
    """Every committed row as one blob (immutable container with a WORM policy in Azure, M9)."""

    def mirror(row: dict[str, Any]) -> None:
        name = f"{prefix}/{str(row['at'])[:10]}/{int(row['seq']):012d}-{row['hash'][:16]}.json"
        blobs.put(AUDIT_CONTAINER, name, json.dumps(row, sort_keys=True).encode())

    return mirror


def actor_kind(principal: StaffPrincipal) -> str:
    if principal.app_only:
        return "integration"
    for role, kind in (
        (StaffRole.HANDLING_LAWYER, "handling_lawyer"),
        (StaffRole.ASSISTANT, "assistant"),
        (StaffRole.ADMIN, "admin"),
    ):
        if role in principal.roles:
            return kind
    return "staff"


class AppAudit:
    def __init__(self, log: SqlAuditLog) -> None:
        self.log = log

    def staff(
        self,
        principal: StaffPrincipal,
        action: str,
        *,
        case_id: str | None = None,
        target: tuple[str, str] | None = None,
        outcome: str = "done",
        **details: Any,
    ) -> None:
        self.record(
            action,
            actor_kind(principal),
            principal.oid,
            case_id=case_id,
            target=target,
            outcome=outcome,
            details=details,
        )

    def record(
        self,
        action: str,
        kind: str,
        actor_id: str,
        *,
        case_id: str | None = None,
        target: tuple[str, str] | None = None,
        outcome: str = "done",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.log.append(
            AuditEntry(
                action=action,
                outcome=outcome,
                actor_kind=kind,
                actor_id=actor_id,
                case_id=case_id,
                target_type=target[0] if target else None,
                target_id=target[1] if target else None,
                details=dict(details or {}),
            )
        )
