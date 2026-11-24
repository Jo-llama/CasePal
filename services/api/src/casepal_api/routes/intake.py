# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Client intake entry: link → one-time code → short session with draft save → submission.

All routes require the header ``X-CasePal-Intake: 1`` (a custom header forces a CORS preflight,
so other sites cannot post to these routes with the user's cookie).
"""

import asyncio
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from casepal_api.db import Case
from casepal_api.links import ActiveSession, IntakeError
from casepal_api.services import Services
from casepal_vault.policy import Principal, PrincipalKind

_STATUS = {
    "link_invalid": 404,
    "locked": 423,
    "rate_limited": 429,
    "code_invalid": 400,
    "session_invalid": 401,
    "invalid_request": 422,
}


def services(request: Request) -> Services:
    svc: Services = request.app.state.services
    return svc


def intake_header(x_casepal_intake: Annotated[str, Header()] = "") -> None:
    if x_casepal_intake != "1":
        raise HTTPException(status_code=403)


router = APIRouter(prefix="/intake", tags=["intake"], dependencies=[Depends(intake_header)])
Svc = Annotated[Services, Depends(services)]


def cookie_name(svc: Services) -> str:
    # __Host- prefix: Secure, Path=/, no Domain — browsers then refuse any weaker variant.
    return "__Host-casepal_session" if svc.settings.cookie_secure else "casepal_session"


def _error(exc: IntakeError) -> HTTPException:
    return HTTPException(status_code=_STATUS.get(exc.code, 400), detail=exc.code)


def current_session(request: Request, svc: Svc) -> ActiveSession:
    try:
        return svc.links.session(request.cookies.get(cookie_name(svc)))
    except IntakeError as exc:
        raise _error(exc) from None


ClientSessionDep = Annotated[ActiveSession, Depends(current_session)]


class StartIn(BaseModel):
    token: str = Field(min_length=10, max_length=128)


@router.post("/start")
async def start(body: StartIn, svc: Svc) -> dict[str, str]:
    try:
        challenge = await asyncio.to_thread(svc.links.start, body.token)
    except IntakeError as exc:
        raise _error(exc) from None
    return {"challenge_id": challenge.challenge_id, "channel": challenge.channel}


class VerifyIn(BaseModel):
    challenge_id: str = Field(max_length=36)
    code: str = Field(max_length=6)


@router.post("/verify")
def verify(body: VerifyIn, response: Response, svc: Svc) -> dict[str, Any]:
    try:
        cookie, session = svc.links.verify(body.challenge_id, body.code)
    except IntakeError as exc:
        raise _error(exc) from None
    response.set_cookie(
        cookie_name(svc),
        cookie,
        max_age=svc.settings.session_absolute_minutes * 60,
        httponly=True,
        secure=svc.settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    return {
        "expires_at": session.expires_at.isoformat(),
        "idle_minutes": svc.settings.session_idle_minutes,
    }


@router.get("/session")
def session_info(session: ClientSessionDep, svc: Svc) -> dict[str, Any]:
    with svc.sessions() as s:
        case = s.get(Case, session.case_id)
    template = svc.templates.get(case.template_id) if case else None
    locale = case.locale if case else "de"
    return {
        "template_id": template.id if template else None,
        "title": template.title.get(locale) if template else None,
        "locale": locale,
        "expires_at": session.expires_at.isoformat(),
        "idle_expires_at": session.idle_expires_at.isoformat(),
    }


def _client_principal(session: ActiveSession) -> Principal:
    return Principal(PrincipalKind.CLIENT_SESSION, session.invitation_id)


@router.get("/draft")
async def get_draft(session: ClientSessionDep, svc: Svc) -> dict[str, Any]:
    text = await asyncio.to_thread(
        svc.vault.load_draft, session.case_id, session.invitation_id, _client_principal(session)
    )
    return {"data": json.loads(text) if text else {}}


class DraftIn(BaseModel):
    data: dict[str, Any]


@router.put("/draft")
async def put_draft(body: DraftIn, session: ClientSessionDep, svc: Svc) -> dict[str, str]:
    payload = json.dumps(body.data, ensure_ascii=False)
    if len(payload) > 100_000:
        raise HTTPException(status_code=413)
    # Raw client data: stored encrypted in the vault, never in the app database.
    await asyncio.to_thread(svc.vault.save_draft, session.case_id, session.invitation_id, payload)
    return {"status": "saved"}


@router.post("/logout")
def logout(request: Request, response: Response, svc: Svc) -> dict[str, str]:
    svc.links.end_session(request.cookies.get(cookie_name(svc)))
    response.delete_cookie(cookie_name(svc), path="/")
    return {"status": "logged_out"}


@router.post("/submit")
def submit(request: Request, response: Response, svc: Svc) -> dict[str, str]:
    """M3: marks the single submission. M4 puts the summary confirmation in front of it."""
    try:
        svc.links.submit(request.cookies.get(cookie_name(svc)))
    except IntakeError as exc:
        raise _error(exc) from None
    response.delete_cookie(cookie_name(svc), path="/")
    return {"status": "submitted"}
