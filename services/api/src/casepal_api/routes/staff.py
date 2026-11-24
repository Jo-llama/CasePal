# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Staff API (lawyer side). Pseudonymised data only — real values go straight to the vault.

Authorisation (brief §5):
* HandlingLawyer: creates cases; for *own* cases captures participants, creates and revokes
  links, assigns assistants.
* Assistant: reads pseudonymised data of cases they are assigned to.
* Admin: configuration only — no case endpoints.
"""

import asyncio
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from casepal_api.auth import AuthError, StaffPrincipal, StaffRole
from casepal_api.db import Case, CaseAssignment, ClientInvitation, Pseudonym, StaffUser
from casepal_api.links import IntakeError
from casepal_api.services import Services
from casepal_core.logging import get_logger
from casepal_core.pii import EntityType, RoleLabel
from casepal_vault.policy import Principal, PrincipalKind
from casepal_vault.store import RevealDenied

router = APIRouter(prefix="/staff", tags=["staff"])
_log = get_logger("staff")

LAWYER = "handling_lawyer"
ASSISTANT = "assistant"


def services(request: Request) -> Services:
    svc: Services = request.app.state.services
    return svc


def staff(request: Request, authorization: Annotated[str, Header()] = "") -> StaffPrincipal:
    bearer = authorization.removeprefix("Bearer ").strip()
    if not bearer:
        raise HTTPException(status_code=401)
    try:
        return services(request).authenticator.authenticate(bearer)
    except AuthError:
        raise HTTPException(status_code=401) from None


Svc = Annotated[Services, Depends(services)]
Staff = Annotated[StaffPrincipal, Depends(staff)]


def _user_id(s: Session, oid: str) -> str:
    user = s.scalar(select(StaffUser).where(StaffUser.entra_oid == oid))
    if user is None:
        user = StaffUser(entra_oid=oid)
        s.add(user)
        s.flush()
    return user.id


def _assignment_role(s: Session, case_id: str, user_id: str) -> str | None:
    now = datetime.now(UTC)
    rows = s.scalars(
        select(CaseAssignment).where(
            CaseAssignment.case_id == case_id,
            CaseAssignment.staff_user_id == user_id,
            or_(CaseAssignment.valid_to.is_(None), CaseAssignment.valid_to > now),
        )
    ).all()
    roles = {r.role for r in rows}
    return LAWYER if LAWYER in roles else (ASSISTANT if ASSISTANT in roles else None)


def _require(s: Session, principal: StaffPrincipal, case_id: str, *, write: bool) -> str:
    """Returns the staff user id; 404 when the caller has no access (no existence oracle)."""
    if s.get(Case, case_id) is None:
        raise HTTPException(status_code=404)
    user_id = _user_id(s, principal.oid)
    role = _assignment_role(s, case_id, user_id)
    if write:
        ok = role == LAWYER and StaffRole.HANDLING_LAWYER in principal.roles
    else:
        ok = (role == LAWYER and StaffRole.HANDLING_LAWYER in principal.roles) or (
            role == ASSISTANT and StaffRole.ASSISTANT in principal.roles
        )
    if not ok:
        raise HTTPException(status_code=404)
    return user_id


# ---- cases ------------------------------------------------------------------------------


class CaseIn(BaseModel):
    reference: str = Field(pattern=r"^[A-Za-z0-9/._-]{1,32}$")  # file number, never a name
    template_id: str = Field(default="kuendigung", pattern=r"^[a-z0-9_]{1,64}$")
    locale: str = Field(default="de", pattern=r"^(de|en|pl)$")


@router.post("/cases", status_code=201)
def create_case(body: CaseIn, svc: Svc, principal: Staff) -> dict[str, str]:
    if StaffRole.HANDLING_LAWYER not in principal.roles:
        raise HTTPException(status_code=403)
    template = svc.templates.get(body.template_id)
    if template is None:
        raise HTTPException(status_code=422, detail="unknown_template")
    with svc.sessions.begin() as s:
        user_id = _user_id(s, principal.oid)
        case = Case(
            reference=body.reference,
            template_id=template.id,
            template_version=template.version,
            locale=body.locale,
            created_by=user_id,
        )
        s.add(case)
        s.flush()
        s.add(CaseAssignment(case_id=case.id, staff_user_id=user_id, role=LAWYER))
        case_id = case.id
    _log.info("case.created", case_id=case_id)
    return {"id": case_id, "status": "draft"}


@router.get("/cases")
def list_cases(svc: Svc, principal: Staff) -> dict[str, list[dict[str, str]]]:
    if not principal.roles & {StaffRole.HANDLING_LAWYER, StaffRole.ASSISTANT}:
        raise HTTPException(status_code=403)
    now = datetime.now(UTC)
    with svc.sessions.begin() as s:
        user_id = _user_id(s, principal.oid)
        rows = s.execute(
            select(Case, CaseAssignment.role)
            .join(CaseAssignment, CaseAssignment.case_id == Case.id)
            .where(
                CaseAssignment.staff_user_id == user_id,
                or_(CaseAssignment.valid_to.is_(None), CaseAssignment.valid_to > now),
            )
            .order_by(Case.created_at.desc())
        ).all()
        allowed = {LAWYER: StaffRole.HANDLING_LAWYER, ASSISTANT: StaffRole.ASSISTANT}
        return {
            "cases": [
                {"id": c.id, "reference": c.reference, "status": c.status, "my_role": role}
                for c, role in rows
                if allowed.get(role) in principal.roles
            ]
        }


@router.get("/cases/{case_id}")
def get_case(case_id: str, svc: Svc, principal: Staff) -> dict[str, object]:
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=False)
        case = s.get(Case, case_id)
        assert case is not None  # noqa: S101 - checked in _require
        pseudonyms = s.scalars(
            select(Pseudonym).where(Pseudonym.case_id == case_id).order_by(Pseudonym.created_at)
        ).all()
        invitations = s.scalars(
            select(ClientInvitation)
            .where(ClientInvitation.case_id == case_id)
            .order_by(ClientInvitation.created_at)
        ).all()
        return {
            "id": case.id,
            "reference": case.reference,
            "template_id": case.template_id,
            "status": case.status,
            "participants": [
                {
                    "token": p.token,
                    "entity_type": p.entity_type,
                    "role": p.role_label,
                    "origin": p.origin,
                }
                for p in pseudonyms
            ],
            "invitations": [
                {
                    "id": i.id,
                    "recipient": i.recipient_token,
                    "channel": i.otp_channel,
                    "expires_at": i.expires_at.isoformat(),
                    "revoked": i.revoked_at is not None,
                    "submitted": i.submitted_at is not None,
                }
                for i in invitations
            ],
        }


# ---- structured capture -----------------------------------------------------------------


class ParticipantIn(BaseModel):
    entity_type: EntityType
    role: RoleLabel | None = None
    value: str = Field(min_length=1, max_length=500)
    aliases: list[str] = Field(default_factory=list, max_length=10)


@router.post("/cases/{case_id}/participants", status_code=201)
async def add_participant(
    case_id: str, body: ParticipantIn, svc: Svc, principal: Staff
) -> dict[str, str]:
    """Real value → vault. The app database keeps only token, type and role."""
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    token = await asyncio.to_thread(
        svc.vault.register, case_id, body.entity_type, body.value, body.role, aliases=body.aliases
    )
    with svc.sessions.begin() as s:
        existing = s.scalar(
            select(Pseudonym).where(Pseudonym.case_id == case_id, Pseudonym.token == token)
        )
        if existing is None:
            s.add(
                Pseudonym(
                    case_id=case_id,
                    token=token,
                    entity_type=body.entity_type.value,
                    role_label=body.role.value if body.role else None,
                    origin="structured",
                )
            )
        elif body.role and existing.role_label is None:
            existing.role_label = body.role.value
    _log.info("participant.added", case_id=case_id, pseudonym=token)
    return {"token": token}


# ---- assignments ------------------------------------------------------------------------


class AssignmentIn(BaseModel):
    oid: str = Field(pattern=r"^[A-Za-z0-9-]{1,64}$")
    role: str = Field(pattern=r"^assistant$")  # handover of the lawyer role: later milestone


@router.post("/cases/{case_id}/assignments", status_code=201)
def assign(case_id: str, body: AssignmentIn, svc: Svc, principal: Staff) -> dict[str, str]:
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
        user_id = _user_id(s, body.oid)
        if _assignment_role(s, case_id, user_id) is None:
            s.add(CaseAssignment(case_id=case_id, staff_user_id=user_id, role=ASSISTANT))
    return {"status": "assigned"}


# ---- client links -----------------------------------------------------------------------


class InvitationIn(BaseModel):
    recipient: str = Field(max_length=48)  # pseudonym of the client, e.g. [PERSON_1]
    channel: str = Field(pattern=r"^(sms|email)$")
    destination: str = Field(max_length=48)  # pseudonym of phone / e-mail, e.g. [TELEFON_1]
    ttl_days: int | None = Field(default=None, ge=1, le=60)


@router.post("/cases/{case_id}/invitations", status_code=201)
def create_invitation(
    case_id: str, body: InvitationIn, svc: Svc, principal: Staff
) -> dict[str, str]:
    with svc.sessions.begin() as s:
        user_id = _require(s, principal, case_id, write=True)
    try:
        created = svc.links.create_invitation(
            case_id, user_id, body.recipient, body.channel, body.destination, body.ttl_days
        )
    except IntakeError:
        raise HTTPException(status_code=422, detail="invalid_recipient_or_destination") from None
    # The link is returned exactly once, for the lawyer to send. It is not stored anywhere.
    return {
        "id": created.invitation_id,
        "link": created.url,
        "expires_at": created.expires_at.isoformat(),
    }


@router.post("/cases/{case_id}/invitations/{invitation_id}/revoke")
def revoke_invitation(
    case_id: str, invitation_id: str, svc: Svc, principal: Staff
) -> dict[str, str]:
    with svc.sessions.begin() as s:
        user_id = _require(s, principal, case_id, write=True)
    try:
        svc.links.revoke(case_id, invitation_id, user_id)
    except IntakeError:
        raise HTTPException(status_code=404) from None
    return {"status": "revoked"}


# ---- documents (M5) ---------------------------------------------------------------------


@router.get("/cases/{case_id}/documents")
def list_documents(case_id: str, svc: Svc, principal: Staff) -> dict[str, list[dict[str, object]]]:
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=False)
    return {
        "documents": [
            {
                "id": d.id,
                "checklist_key": d.checklist_key,
                "status": d.status,
                "reason": d.reason,
                "kind": d.kind,
                "pages": d.page_count,
                "size_bytes": d.size_bytes,
                "sha256": d.sha256,
            }
            for d in svc.documents.for_case(case_id)
        ]
    }


@router.get("/cases/{case_id}/documents/{document_id}/redacted")
def redacted_document(case_id: str, document_id: str, svc: Svc, principal: Staff) -> Response:
    """Redacted copy: handling lawyer and assigned assistants."""
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=False)
    data = svc.documents.redacted(case_id, document_id)
    if data is None:
        raise HTTPException(status_code=404)
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{document_id}-geschwaerzt.pdf"'},
    )


_MEDIA = {"pdf": "application/pdf", "png": "image/png", "jpeg": "image/jpeg"}


@router.get("/cases/{case_id}/documents/{document_id}/original")
def original_document(case_id: str, document_id: str, svc: Svc, principal: Staff) -> Response:
    """Original: handling lawyer only (brief §2). The vault checks and audits the key opening."""
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    try:
        found = svc.documents.original(
            case_id, document_id, Principal(PrincipalKind.HANDLING_LAWYER, principal.oid)
        )
    except RevealDenied:
        raise HTTPException(status_code=404) from None
    if found is None:
        raise HTTPException(status_code=404)
    data, kind = found
    return Response(
        data,
        media_type=_MEDIA.get(kind, "application/octet-stream"),
        headers={"Content-Disposition": f'attachment; filename="{document_id}-original.{kind}"'},
    )
