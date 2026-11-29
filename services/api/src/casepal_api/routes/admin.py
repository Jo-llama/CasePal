# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Admin API (brief §5): configuration and audit only — no case content.

Audit rows hold IDs, codes and pseudonyms; an admin cannot reveal anything with them.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select

from casepal_api.auth import StaffPrincipal, StaffRole
from casepal_api.db import Case
from casepal_api.routes.staff import Svc, audit, staff
from casepal_core.audit import merge
from casepal_vault.client import VaultUnavailable

router = APIRouter(prefix="/admin", tags=["admin"])


def admin(principal: Annotated[StaffPrincipal, Depends(staff)]) -> StaffPrincipal:
    if StaffRole.ADMIN not in principal.roles:
        raise HTTPException(status_code=403)
    return principal


Admin = Annotated[StaffPrincipal, Depends(admin)]


@router.get("/audit")
def audit_events(
    svc: Svc,
    principal: Admin,
    case_id: str | None = None,
    after_seq: int = 0,
    limit: int = 200,
) -> dict[str, object]:
    app_events = (
        svc.audit.log.list(case_id=case_id, after_seq=after_seq, limit=limit) if svc.audit else []
    )
    try:
        vault_events = svc.vault.audit_events(case_id=case_id, after_seq=after_seq, limit=limit)
    except VaultUnavailable:
        raise HTTPException(status_code=503, detail="vault_unavailable") from None
    return {"events": merge(app_events, vault_events, source_names=["app", "vault"])}


@router.get("/audit/verify")
def verify(svc: Svc, principal: Admin) -> dict[str, object]:
    """Recompute both hash chains (app and vault)."""
    app = svc.audit.log.verify().as_dict() if svc.audit else {"ok": False, "rows": 0}
    try:
        vault = svc.vault.audit_verify()
    except VaultUnavailable:
        raise HTTPException(status_code=503, detail="vault_unavailable") from None
    audit(svc).staff(principal, "audit.verified", ok=bool(app["ok"] and vault["ok"]))
    return {"app": app, "vault": vault}


@router.get("/overview")
def overview(svc: Svc, principal: Admin) -> dict[str, object]:
    """Configuration and counts — no case data."""
    with svc.sessions() as s:
        by_status = dict(s.execute(select(Case.status, func.count()).group_by(Case.status)).all())
    settings = svc.settings
    return {
        "cases_by_status": {str(k): int(v) for k, v in by_status.items()},
        "config": {
            "env": settings.env.value,
            "staff_auth": settings.staff_auth,
            "llm_provider": settings.llm_provider.value,
            "retention_days": settings.retention_days,
            "stale_case_days": settings.stale_case_days,
            "export_ttl_days": settings.export_ttl_days,
            "link_ttl_days": settings.link_ttl_days,
            "templates": [t.id for t in svc.templates.all()],
        },
    }
