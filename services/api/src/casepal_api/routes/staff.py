# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Staff API (lawyer side). Pseudonymised data only — real values go straight to the vault.

Authorisation (brief §5):
* HandlingLawyer: creates cases; for *own* cases captures participants, creates and revokes
  links, assigns assistants.
* Assistant: reads pseudonymised data of cases they are assigned to.
* Admin: configuration only — no case endpoints.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from casepal_api.analysis.deadlines import compute as compute_deadlines
from casepal_api.analysis.render import reidentified, to_docx, to_pdf, tokens_in
from casepal_api.audit import AppAudit
from casepal_api.auth import AuthError, StaffPrincipal, StaffRole
from casepal_api.db import (
    Case,
    CaseAlert,
    CaseAssignment,
    ClientInvitation,
    Fact,
    Message,
    Pseudonym,
    Report,
    StaffUser,
)
from casepal_api.exports import ExportError
from casepal_api.links import IntakeError
from casepal_api.services import Services
from casepal_core.audit import merge
from casepal_core.logging import get_logger
from casepal_core.pii import EntityType, RoleLabel
from casepal_legal.holidays import Bundesland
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
        principal = services(request).authenticator.authenticate(bearer)
    except AuthError:
        raise HTTPException(status_code=401) from None
    if principal.app_only:  # integrations use /export, never staff routes
        raise HTTPException(status_code=403)
    return principal


Svc = Annotated[Services, Depends(services)]
Staff = Annotated[StaffPrincipal, Depends(staff)]


def lawyer_principal(principal: StaffPrincipal) -> Principal:
    """Vault principal with the user's bearer as proof: the vault verifies it itself."""
    return Principal(PrincipalKind.HANDLING_LAWYER, principal.oid, principal.token)


class _NoAudit:
    def staff(self, *args: object, **kwargs: object) -> None:
        return None


def audit(svc: Services) -> AppAudit | _NoAudit:
    return svc.audit if svc.audit is not None else _NoAudit()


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
    case_id = str(uuid.uuid4())
    try:  # the vault binds the case to this lawyer (verified token, ADR-0022)
        svc.vault.bind_owner(case_id, lawyer_principal(principal))
    except RevealDenied:
        raise HTTPException(status_code=403) from None
    with svc.sessions.begin() as s:
        user_id = _user_id(s, principal.oid)
        case = Case(
            id=case_id,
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
    audit(svc).staff(principal, "case.created", case_id=case_id, template=template.id)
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
            "my_role": _assignment_role(s, case_id, _user_id(s, principal.oid)),
            "bundesland": case.bundesland,
            "created_at": case.created_at.isoformat(),
            "closed_at": case.closed_at.isoformat() if case.closed_at else None,
            "purge_after": case.purge_after.isoformat() if case.purge_after else None,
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
    audit(svc).staff(
        principal,
        "participant.added",
        case_id=case_id,
        tokens=[token],
        entity_type=body.entity_type.value.lower(),
    )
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
    audit(svc).staff(principal, "assignment.added", case_id=case_id, target=("staff", body.oid))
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
    audit(svc).staff(
        principal,
        "invitation.created",
        case_id=case_id,
        target=("invitation", created.invitation_id),
        channel=body.channel,
    )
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
    audit(svc).staff(
        principal, "invitation.revoked", case_id=case_id, target=("invitation", invitation_id)
    )
    return {"status": "revoked"}


# ---- documents (M5) ---------------------------------------------------------------------


@router.get("/cases/{case_id}/documents")
def list_documents(
    case_id: str, svc: Svc, principal: Staff, view: str = "pseudonymised"
) -> dict[str, object]:
    """Overview: the checklist with what arrived for each item, and per document its name,
    item, receipt and the facts read from it. ``view=real``: handling lawyer only (vault)."""
    _view(view)
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=(view == "real"))
        case = s.get(Case, case_id)
        facts = s.scalars(
            select(Fact)
            .where(
                Fact.case_id == case_id,
                Fact.superseded_by.is_(None),
                Fact.source_document_id.is_not(None),
            )
            .order_by(Fact.source_page, Fact.created_at)
        ).all()
        template = svc.templates.get(case.template_id) if case else None
        fact_labels = {f.key: f.report_label for f in template.facts} if template else {}
        by_document: dict[str, list[dict[str, object]]] = {}
        for f in facts:
            by_document.setdefault(f.source_document_id or "", []).append(
                {
                    "label": fact_labels.get(f.key, f.key),
                    "value": f.value,
                    "certainty": f.certainty,
                    "page": f.source_page,
                }
            )

    def type_label(doc_type: str | None) -> str | None:
        spec = template.document_type(doc_type) if template and doc_type else None
        return spec.label if spec else None

    def item_label(key: str | None) -> str | None:
        spec = template.document(key) if template and key else None
        return spec.label if spec else None

    documents = svc.documents.for_case(case_id)
    rows: list[dict[str, object]] = [
        {
            "id": d.id,
            "checklist_key": d.checklist_key,
            "checklist_label": item_label(d.checklist_key),
            "type_label": type_label(d.doc_type),
            "status": d.status,
            "reason": d.reason,
            "kind": d.kind,
            "pages": d.page_count,
            "size_bytes": d.size_bytes,
            "sha256": d.sha256,
            "received_at": d.created_at.isoformat(),
            "facts": by_document.get(d.id, []),
        }
        for d in documents
    ]
    if view == "real":
        mapping = _mapping(svc, principal, case_id, tokens_in(rows))
        rows = reidentified(rows, mapping)
        audit(svc).staff(
            principal, "documents.viewed_real", case_id=case_id, tokens=sorted(mapping)
        )
    checklist = [
        {
            "key": item.key,
            "label": item.label,
            "documents": [d.id for d in documents if d.checklist_key == item.key],
        }
        for item in (template.documents if template else ())
    ]
    return {"view": view, "checklist": checklist, "documents": rows}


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
        found = svc.documents.original(case_id, document_id, lawyer_principal(principal))
    except RevealDenied:
        raise HTTPException(status_code=404) from None
    if found is None:
        raise HTTPException(status_code=404)
    data, kind = found
    audit(svc).staff(
        principal, "document.original_downloaded", case_id=case_id, target=("document", document_id)
    )
    return Response(
        data,
        media_type=_MEDIA.get(kind, "application/octet-stream"),
        headers={"Content-Disposition": f'attachment; filename="{document_id}-original.{kind}"'},
    )


# ---- analysis reports (M7) -----------------------------------------------------------------


def _report_row(r: Report) -> dict[str, str | None]:
    return {
        "id": r.id,
        "status": r.status,
        "trigger": r.trigger,
        "reason": r.reason,
        "created_at": r.created_at.isoformat(),
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


@router.post("/cases/{case_id}/reports", status_code=202)
async def start_report(case_id: str, svc: Svc, principal: Staff) -> dict[str, str | None]:
    """Handling lawyer: (re-)run the analysis, e.g. after new documents."""
    if svc.analysis is None or svc.analysis_jobs is None:
        raise HTTPException(status_code=503, detail="analysis_not_configured")
    with svc.sessions.begin() as s:
        user_id = _require(s, principal, case_id, write=True)
    report_id = svc.analysis.create(case_id, "staff", requested_by=user_id)
    audit(svc).staff(principal, "report.requested", case_id=case_id, target=("report", report_id))
    await svc.analysis_jobs.enqueue(report_id)
    with svc.sessions() as s:
        report = s.get(Report, report_id)
        if report is None:
            raise HTTPException(status_code=404)
        return _report_row(report)


@router.get("/cases/{case_id}/reports")
def list_reports(
    case_id: str, svc: Svc, principal: Staff
) -> dict[str, list[dict[str, str | None]]]:
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=False)
        rows = s.scalars(
            select(Report).where(Report.case_id == case_id).order_by(Report.created_at.desc())
        ).all()
        return {"reports": [_report_row(r) for r in rows]}


def _report_content(
    svc: Services, principal: StaffPrincipal, case_id: str, report_id: str, view: str
) -> dict[str, object]:
    if view not in ("pseudonymised", "real"):
        raise HTTPException(status_code=422, detail="invalid_view")
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=(view == "real"))  # real values: lawyer only
        report = s.get(Report, report_id)
        if report is None or report.case_id != case_id:
            raise HTTPException(status_code=404)
        if report.status != "ready" or report.content is None:
            raise HTTPException(status_code=409, detail=f"report_{report.status}")
        content = report.content
    if view == "pseudonymised":
        return content
    tokens = sorted(tokens_in(content))
    try:
        mapping = svc.vault.reveal(case_id, tokens, lawyer_principal(principal)) if tokens else {}
    except RevealDenied:
        raise HTTPException(status_code=404) from None
    _log.info("report.revealed", case_id=case_id, report_id=report_id, count=len(mapping))
    audit(svc).staff(
        principal,
        "report.viewed_real",
        case_id=case_id,
        target=("report", report_id),
        tokens=sorted(mapping),
    )
    return reidentified(content, mapping)  # type: ignore[no-any-return]


@router.get("/cases/{case_id}/reports/{report_id}")
def get_report(
    case_id: str, report_id: str, svc: Svc, principal: Staff, view: str = "pseudonymised"
) -> dict[str, object]:
    return {"view": view, "report": _report_content(svc, principal, case_id, report_id, view)}


_EXPORTS = {
    "pdf": ("application/pdf", to_pdf),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        to_docx,
    ),
}


@router.get("/cases/{case_id}/reports/{report_id}/export.{fmt}")
def export_report(
    case_id: str,
    report_id: str,
    fmt: str,
    svc: Svc,
    principal: Staff,
    view: str = "pseudonymised",
) -> Response:
    if fmt not in _EXPORTS:
        raise HTTPException(status_code=404)
    content = _report_content(svc, principal, case_id, report_id, view)
    media, render = _EXPORTS[fmt]
    data = render(content, view)
    _log.info("report.exported", case_id=case_id, report_id=report_id, status=f"{fmt}_{view}")
    audit(svc).staff(
        principal,
        "report.downloaded",
        case_id=case_id,
        target=("report", report_id),
        format=fmt,
        view=view,
    )
    return Response(
        data,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="bericht-{report_id[:8]}-{view}.{fmt}"',
            "Cache-Control": "no-store",
        },
    )


class BundeslandIn(BaseModel):
    bundesland: Bundesland | None


@router.put("/cases/{case_id}/bundesland")
def set_bundesland(
    case_id: str, body: BundeslandIn, svc: Svc, principal: Staff
) -> dict[str, str | None]:
    """Bundesland of the competent labour court (public holidays for § 193 BGB)."""
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
        case = s.get(Case, case_id)
        if case is None:  # pragma: no cover - _require checked it
            raise HTTPException(status_code=404)
        case.bundesland = body.bundesland.value if body.bundesland else None
    audit(svc).staff(
        principal,
        "case.bundesland_set",
        case_id=case_id,
        bundesland=(body.bundesland.value.lower() if body.bundesland else "none"),
    )
    if svc.deadlines is not None:
        svc.deadlines.check(case_id)
    return {"bundesland": body.bundesland.value if body.bundesland else None}


@router.get("/cases/{case_id}/deadlines")
def deadlines(case_id: str, svc: Svc, principal: Staff) -> dict[str, list[dict[str, object]]]:
    """Computed live from the current facts (ADR-0012); always 'to be confirmed by the lawyer'."""
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=False)
        case = s.get(Case, case_id)
        if case is None:  # pragma: no cover - _require checked it
            raise HTTPException(status_code=404)
        facts = list(
            s.scalars(select(Fact).where(Fact.case_id == case_id, Fact.superseded_by.is_(None)))
        )
        found = compute_deadlines(case, facts, datetime.now(UTC).date())
    return {"deadlines": [d.as_dict() for d in found]}


@router.get("/cases/{case_id}/alerts")
def alerts(case_id: str, svc: Svc, principal: Staff) -> dict[str, list[dict[str, str | None]]]:
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=False)
        rows = s.scalars(
            select(CaseAlert).where(CaseAlert.case_id == case_id).order_by(CaseAlert.created_at)
        ).all()
        return {
            "alerts": [
                {
                    "id": a.id,
                    "kind": a.kind,
                    "due_date": a.due_date,
                    "created_at": a.created_at.isoformat(),
                    "acknowledged_at": a.acknowledged_at.isoformat() if a.acknowledged_at else None,
                }
                for a in rows
            ]
        }


@router.post("/cases/{case_id}/alerts/{alert_id}/ack")
def acknowledge_alert(case_id: str, alert_id: str, svc: Svc, principal: Staff) -> dict[str, str]:
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
        alert = s.get(CaseAlert, alert_id)
        if alert is None or alert.case_id != case_id:
            raise HTTPException(status_code=404)
        alert.acknowledged_at = datetime.now(UTC)
    audit(svc).staff(principal, "alert.acknowledged", case_id=case_id, target=("alert", alert_id))
    return {"status": "acknowledged"}


# ---- M8: panel endpoints -------------------------------------------------------------------


@router.get("/me")
def me(principal: Staff) -> dict[str, object]:
    return {"oid": principal.oid, "roles": sorted(r.value for r in principal.roles)}


def _mapping(
    svc: Services, principal: StaffPrincipal, case_id: str, tokens: set[str]
) -> dict[str, str]:
    if not tokens:
        return {}
    try:
        return svc.vault.reveal(case_id, sorted(tokens), lawyer_principal(principal))
    except RevealDenied:
        raise HTTPException(status_code=404) from None


def _view(view: str) -> str:
    if view not in ("pseudonymised", "real"):
        raise HTTPException(status_code=422, detail="invalid_view")
    return view


@router.get("/cases/{case_id}/facts")
def case_facts(
    case_id: str, svc: Svc, principal: Staff, view: str = "pseudonymised"
) -> dict[str, object]:
    """Current facts with source and certainty. ``view=real``: handling lawyer only (vault)."""
    _view(view)
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=(view == "real"))
        case = s.get(Case, case_id)
        facts = s.scalars(
            select(Fact)
            .where(Fact.case_id == case_id, Fact.superseded_by.is_(None))
            .order_by(Fact.created_at)
        ).all()
        template = svc.templates.get(case.template_id) if case else None
        labels = {f.key: f.report_label for f in template.facts} if template else {}
        rows = [
            {
                "id": f.id,
                "key": f.key,
                "label": labels.get(f.key, f.key),
                "value": f.value,
                "certainty": f.certainty,
                "status": f.status,
                "source": f.source_kind,
                "page": f.source_page,
            }
            for f in facts
        ]
    if view == "real":
        mapping = _mapping(svc, principal, case_id, tokens_in(rows))
        rows = reidentified(rows, mapping)
        audit(svc).staff(principal, "facts.viewed_real", case_id=case_id, tokens=sorted(mapping))
    return {"view": view, "facts": rows}


@router.get("/cases/{case_id}/messages")
def case_messages(
    case_id: str, svc: Svc, principal: Staff, view: str = "pseudonymised"
) -> dict[str, object]:
    """Chat transcript (pseudonymised as stored; real values for the handling lawyer)."""
    _view(view)
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=(view == "real"))
        messages = s.scalars(
            select(Message).where(Message.case_id == case_id).order_by(Message.seq)
        ).all()
        rows = [
            {
                "seq": m.seq,
                "sender": m.sender,
                "status": m.status,
                "text": m.text if m.status == "accepted" else None,
                "created_at": m.created_at.isoformat(),
            }
            for m in messages
        ]
    if view == "real":
        mapping = _mapping(svc, principal, case_id, tokens_in(rows))
        rows = reidentified(rows, mapping)
        audit(svc).staff(principal, "messages.viewed_real", case_id=case_id, tokens=sorted(mapping))
    return {"view": view, "messages": rows}


class CloseIn(BaseModel):
    purge_in_days: int | None = Field(default=None, ge=0, le=3650)


@router.post("/cases/{case_id}/close")
def close_case(case_id: str, body: CloseIn, svc: Svc, principal: Staff) -> dict[str, str]:
    """Handling lawyer: close the case; it is purged after the retention period (ADR-0016)."""
    if svc.retention is None:
        raise HTTPException(status_code=503)
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    purge_after = svc.retention.close(case_id, body.purge_in_days)
    audit(svc).staff(
        principal, "case.closed", case_id=case_id, purge_after=purge_after.date().isoformat()
    )
    return {"status": "closed", "purge_after": purge_after.isoformat()}


@router.post("/cases/{case_id}/reopen")
def reopen_case(case_id: str, svc: Svc, principal: Staff) -> dict[str, str]:
    if svc.retention is None:
        raise HTTPException(status_code=503)
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    try:
        svc.retention.reopen(case_id)
    except LookupError:
        raise HTTPException(status_code=409, detail="not_closed") from None
    audit(svc).staff(principal, "case.reopened", case_id=case_id)
    return {"status": "reopened"}


@router.get("/cases/{case_id}/audit")
def case_audit(case_id: str, svc: Svc, principal: Staff) -> dict[str, object]:
    """Handling lawyer: who did what in this case, from both audit chains (IDs/pseudonyms)."""
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    app_events = svc.audit.log.list(case_id=case_id, limit=1000) if svc.audit else []
    vault_events = svc.vault.audit_events(case_id=case_id, limit=1000)
    return {"events": merge(app_events, vault_events, source_names=["app", "vault"])}


class ExportIn(BaseModel):
    report_id: str = Field(min_length=1, max_length=36)


@router.post("/cases/{case_id}/exports", status_code=201)
def release_export(case_id: str, body: ExportIn, svc: Svc, principal: Staff) -> dict[str, object]:
    """Handling lawyer: release a report with real values for the DMS (ADR-0022)."""
    if svc.exports is None:
        raise HTTPException(status_code=503)
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    try:
        row = svc.exports.release(case_id, body.report_id, lawyer_principal(principal))
    except ExportError as exc:
        raise HTTPException(status_code=404 if exc.reason == "not_found" else 409,
                            detail=exc.reason) from None  # fmt: skip
    except RevealDenied:
        raise HTTPException(status_code=404) from None
    audit(svc).staff(
        principal,
        "export.released",
        case_id=case_id,
        target=("export", row["id"]),
        report=body.report_id,
    )
    return row


@router.get("/cases/{case_id}/exports")
def list_exports(case_id: str, svc: Svc, principal: Staff) -> dict[str, object]:
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    return {"exports": svc.exports.for_case(case_id) if svc.exports else []}


@router.get("/cases/{case_id}/exports/{export_id}/download")
def download_export(case_id: str, export_id: str, svc: Svc, principal: Staff) -> Response:
    if svc.exports is None:
        raise HTTPException(status_code=503)
    with svc.sessions.begin() as s:
        _require(s, principal, case_id, write=True)
    try:
        found_case, package = svc.exports.open(
            export_id, lawyer_principal(principal), mark_fetched=False
        )
    except (ExportError, RevealDenied):
        raise HTTPException(status_code=404) from None
    if found_case != case_id:
        raise HTTPException(status_code=404)
    audit(svc).staff(principal, "export.downloaded", case_id=case_id, target=("export", export_id))
    return Response(
        package,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="export-{export_id[:8]}.zip"',
            "Cache-Control": "no-store",
        },
    )
