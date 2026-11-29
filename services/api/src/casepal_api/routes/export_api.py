# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Export API for the firm's DMS / case management system (ADR-0016, ADR-0022).

Machine to machine: an Entra app-only token with the app role ``Export.Read``. Only packages the
handling lawyer released are visible. Opening a package is verified and audited by the vault.

GET  /export/v1/packages                → released packages (metadata only)
GET  /export/v1/packages/{id}           → the ZIP (report.json, report.pdf, report.docx, manifest)
POST /export/v1/packages/{id}/ack       → stored in the DMS: CasePal deletes the package
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from casepal_api.auth import AuthError, StaffPrincipal, StaffRole
from casepal_api.exports import ExportError
from casepal_api.routes.staff import Svc, audit, services
from casepal_vault.policy import Principal, PrincipalKind
from casepal_vault.store import RevealDenied

router = APIRouter(prefix="/export/v1", tags=["export"])


def integration(request: Request, authorization: Annotated[str, Header()] = "") -> StaffPrincipal:
    bearer = authorization.removeprefix("Bearer ").strip()
    if not bearer:
        raise HTTPException(status_code=401)
    try:
        principal = services(request).authenticator.authenticate(bearer)
    except AuthError:
        raise HTTPException(status_code=401) from None
    if not principal.app_only or StaffRole.EXPORT_READ not in principal.roles:
        raise HTTPException(status_code=403)
    return principal


Integration = Annotated[StaffPrincipal, Depends(integration)]


@router.get("/packages")
def packages(svc: Svc, principal: Integration) -> dict[str, object]:
    if svc.exports is None:
        raise HTTPException(status_code=503)
    return {"packages": svc.exports.available()}


@router.get("/packages/{export_id}")
def fetch(export_id: str, svc: Svc, principal: Integration) -> Response:
    if svc.exports is None:
        raise HTTPException(status_code=503)
    vault_principal = Principal(PrincipalKind.EXPORT_INTEGRATION, principal.oid, principal.token)
    try:
        case_id, package = svc.exports.open(export_id, vault_principal, mark_fetched=True)
    except (ExportError, RevealDenied):
        raise HTTPException(status_code=404) from None
    audit(svc).staff(principal, "export.fetched", case_id=case_id, target=("export", export_id))
    return Response(
        package,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="casepal-export-{export_id}.zip"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/packages/{export_id}/ack")
def acknowledge(export_id: str, svc: Svc, principal: Integration) -> dict[str, str]:
    if svc.exports is None:
        raise HTTPException(status_code=503)
    try:
        case_id = svc.exports.acknowledge(export_id)
    except ExportError:
        raise HTTPException(status_code=404) from None
    audit(svc).staff(
        principal, "export.acknowledged", case_id=case_id, target=("export", export_id)
    )
    return {"status": "acknowledged"}
