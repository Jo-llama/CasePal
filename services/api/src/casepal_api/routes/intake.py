# FastAPI resolves dependency annotations at runtime: no "from __future__ import annotations".
"""Client intake: link → one-time code → session → chat with the agent → summary → confirmation.

All routes require the header ``X-CasePal-Intake: 1`` (a custom header forces a CORS preflight,
so other sites cannot post to these routes with the user's cookie).
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from casepal_api.agent.agent import (
    Delta,
    DocumentRequested,
    DocumentToRead,
    MessageBlocked,
    TurnDone,
)
from casepal_api.db import Case, Document, DocumentRequest, Fact, Message, SummaryConfirmation
from casepal_api.documents import UploadError
from casepal_api.gate import Blocked, GateError
from casepal_api.links import ActiveSession, IntakeError
from casepal_api.services import Services
from casepal_core.logging import get_logger
from casepal_core.sealed import Provenance, restore
from casepal_docs.formats import MAX_BYTES
from casepal_vault.policy import Principal, PrincipalKind

_log = get_logger("intake")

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


# ---- chat (M4) ---------------------------------------------------------------------------


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


def _sse(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


@router.post("/messages")
async def post_message(body: MessageIn, session: ClientSessionDep, svc: Svc) -> StreamingResponse:
    """Streams the agent's answer as server-sent events. The client text is pseudonymised
    synchronously before anything reaches the model; if that fails, the client gets a neutral
    notice and nothing is sent (fail closed)."""

    async def events() -> AsyncIterator[bytes]:
        try:
            async for event in svc.agent.turn(session.case_id, session.invitation_id, body.text):
                if isinstance(event, Delta):
                    yield _sse({"type": "delta", "text": event.text})
                elif isinstance(event, MessageBlocked):
                    yield _sse({"type": "blocked", "message_key": event.message_key})
                elif isinstance(event, DocumentRequested):
                    yield _sse(
                        {
                            "type": "document",
                            "key": event.key,
                            "label": event.label,
                            "reason": event.reason,
                        }
                    )
                elif isinstance(event, TurnDone):
                    yield _sse({"type": "done", "summary_ready": event.summary_ready})
        except GateError:
            yield _sse({"type": "error", "message_key": "intake.try_again"})
        except Exception as exc:
            _log.error("intake.turn_failed", case_id=session.case_id, exc_info=exc)
            yield _sse({"type": "error", "message_key": "intake.try_again"})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/messages")
async def history(session: ClientSessionDep, svc: Svc) -> dict[str, Any]:
    """The client's own view: their raw messages from the vault, agent replies re-identified."""
    principal = _client_principal(session)
    mapping = await svc.agent.client_mapping(session.case_id, session.invitation_id)
    with svc.sessions() as s:
        rows = list(
            s.scalars(
                select(Message).where(Message.case_id == session.case_id).order_by(Message.seq)
            )
        )
        docs = list(
            s.scalars(
                select(DocumentRequest)
                .where(DocumentRequest.case_id == session.case_id)
                .order_by(DocumentRequest.created_at)
            )
        )
    out: list[dict[str, Any]] = []
    for m in rows:
        if m.sender == "client":
            raw = await asyncio.to_thread(
                svc.vault.read_raw_message, session.case_id, m.id, principal
            )
            out.append({"sender": "client", "text": raw or "", "blocked": m.status != "accepted"})
        elif m.text:
            out.append(
                {"sender": "agent", "text": svc.agent.reidentify(m.text, mapping), "blocked": False}
            )
    template = svc.agent.template_for(session.case_id)
    documents = []
    for d in docs:
        spec = template.document(d.checklist_key)
        if spec is not None:
            documents.append(
                {"key": spec.key, "label": spec.label, "reason": spec.reason, "status": d.status}
            )
    return {
        "messages": out,
        "documents": documents,
        "summary_ready": svc.agent.summary_ready(session.case_id, template),
    }


# ---- documents (M5) ------------------------------------------------------------------------


def _document_view(svc: Services, template_id: str, doc: Document) -> dict[str, Any]:
    template = svc.templates.get(template_id)
    spec = template.document(doc.checklist_key) if template and doc.checklist_key else None
    doc_type = template.document_type(doc.doc_type) if template and doc.doc_type else None
    return {
        "id": doc.id,
        "checklist_key": doc.checklist_key,
        "label": spec.label if spec else None,
        "type_label": doc_type.label if doc_type else None,
        "status": doc.status,
        "reason": doc.reason,
        "checked": doc.checked,
    }


@router.post("/documents", status_code=202)
async def upload_document(
    session: ClientSessionDep,
    svc: Svc,
    file: Annotated[UploadFile, File()],
    checklist_key: Annotated[str | None, Form(max_length=64)] = None,
) -> dict[str, Any]:
    template = svc.agent.template_for(session.case_id)
    if checklist_key is not None and template.document(checklist_key) is None:
        raise HTTPException(status_code=422, detail="unknown_document")
    data = await file.read(MAX_BYTES + 1)
    try:
        document_id = await asyncio.to_thread(
            svc.documents.upload, session.case_id, data, checklist_key
        )
    except UploadError as exc:
        code = (
            413 if exc.reason == "too_large" else 415 if exc.reason == "unsupported_type" else 422
        )
        raise HTTPException(status_code=code, detail=exc.reason) from None
    finally:
        del data
    await svc.jobs.enqueue(document_id)
    doc = next(d for d in svc.documents.for_case(session.case_id) if d.id == document_id)
    return _document_view(svc, template.id, doc)


@router.get("/documents")
def list_documents(session: ClientSessionDep, svc: Svc) -> dict[str, Any]:
    template = svc.agent.template_for(session.case_id)
    return {
        "documents": [
            _document_view(svc, template.id, d) for d in svc.documents.for_case(session.case_id)
        ]
    }


class CheckDocumentsBody(BaseModel):
    document_ids: list[str] = Field(min_length=1, max_length=20)


@router.post("/documents/check")
async def check_documents(
    body: CheckDocumentsBody, session: ClientSessionDep, svc: Svc
) -> StreamingResponse:
    """Several documents dropped at once: the agent reads them all and answers once (SSE)."""
    return _check(session, svc, list(dict.fromkeys(body.document_ids)))


@router.post("/documents/{document_id}/check")
async def check_document(
    document_id: str, session: ClientSessionDep, svc: Svc
) -> StreamingResponse:
    """The agent reads the pseudonymised pages and asks about contradictions (SSE)."""
    return _check(session, svc, [document_id])


def _check(session: ActiveSession, svc: Services, document_ids: list[str]) -> StreamingResponse:
    own = {d.id: d for d in svc.documents.for_case(session.case_id)}
    if any(i not in own for i in document_ids):
        raise HTTPException(status_code=404)
    for doc in (own[i] for i in document_ids):
        if doc.status != "ready" or doc.checked:
            raise HTTPException(
                status_code=409, detail=doc.status if doc.status != "ready" else "checked"
            )
    documents = [
        DocumentToRead(
            i,
            own[i].checklist_key,
            [
                (p.page_no, restore("pseudonymised", p.text, session.case_id, p.receipt))  # type: ignore[misc]
                for p in svc.documents.pages(session.case_id, i)
                if p.text and p.receipt
            ],
        )
        for i in document_ids
    ]
    for i in document_ids:
        svc.documents.mark_checked(i)

    async def events() -> AsyncIterator[bytes]:
        try:
            async for event in svc.agent.documents_turn(
                session.case_id, session.invitation_id, documents
            ):
                if isinstance(event, Delta):
                    yield _sse({"type": "delta", "text": event.text})
                elif isinstance(event, TurnDone):
                    yield _sse({"type": "done", "summary_ready": event.summary_ready})
        except Exception as exc:
            _log.error("intake.document_check_failed", case_id=session.case_id, exc_info=exc)
            yield _sse({"type": "error", "message_key": "intake.try_again"})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ---- summary, correction, confirmation (M4) ------------------------------------------------


@router.get("/summary")
async def summary(session: ClientSessionDep, svc: Svc) -> dict[str, Any]:
    template = svc.agent.template_for(session.case_id)
    mapping = await svc.agent.client_mapping(session.case_id, session.invitation_id)
    facts = svc.agent.current_facts(session.case_id)
    by_key: dict[str, list[Fact]] = {}
    for f in facts:
        by_key.setdefault(f.key, []).append(f)
    items = []
    for spec in template.facts:
        current = by_key.get(spec.key, [])
        items.append(
            {
                "key": spec.key,
                "label": spec.label,
                "required": spec.required,
                "facts": [
                    {
                        "id": f.id,
                        "value": svc.agent.reidentify(f.value, mapping),
                        "certainty": f.certainty,
                        "corrected": f.source_kind == "client_correction",
                        "from_document": f.source_kind == "document",
                    }
                    for f in current
                ],
            }
        )
    questions = [
        {"id": f.id, "value": svc.agent.reidentify(f.value, mapping)}
        for f in by_key.get("rechtsfrage_mandant", [])
    ]
    other = [
        {"id": f.id, "value": svc.agent.reidentify(f.value, mapping), "certainty": f.certainty}
        for f in by_key.get("sonstiges", [])
    ]
    return {
        "items": items,
        "other": other,
        "questions_for_lawyer": questions,
        "fact_ids": [f.id for f in facts],
    }


class CorrectionIn(BaseModel):
    value: str = Field(min_length=1, max_length=2000)
    unknown: bool = False


@router.put("/summary/facts/{key}")
async def correct_fact(
    key: str, body: CorrectionIn, session: ClientSessionDep, svc: Svc
) -> dict[str, Any]:
    """The client corrects a fact in their own words. The new text goes through the same gate
    (pseudonymisation, second scan, fail closed) before it is stored."""
    template = svc.agent.template_for(session.case_id)
    if template.fact(key) is None:
        raise HTTPException(status_code=404)
    text = "Ich weiß es nicht." if body.unknown else body.value
    message_id = str(uuid.uuid4())
    try:
        outcome = await svc.gate.admit(session.case_id, message_id, text)
    except GateError:
        raise HTTPException(status_code=503, detail="try_again") from None
    if isinstance(outcome, Blocked):
        return {"status": "under_review", "message_key": outcome.message_key}
    with svc.sessions.begin() as s:
        fact = Fact(
            case_id=session.case_id,
            key=key,
            value=outcome.content.text,
            value_provenance=Provenance.PSEUDONYMISED.value,
            value_receipt=outcome.content.receipt,
            certainty="unbekannt" if body.unknown else "sicher",
            status="corrected",
            source_kind="client_correction",
            source_message_id=message_id,
        )
        s.add(fact)
        s.flush()
        for old in s.scalars(
            select(Fact).where(
                Fact.case_id == session.case_id,
                Fact.key == key,
                Fact.superseded_by.is_(None),
                Fact.id != fact.id,
                Fact.source_kind != "document",  # what a document says stays beside it
            )
        ):
            old.superseded_by = fact.id
        fact_id = fact.id
    if svc.deadlines is not None and key == "zugang_datum":
        await asyncio.to_thread(svc.deadlines.check, session.case_id)
    return {"status": "corrected", "id": fact_id}


class ConfirmIn(BaseModel):
    fact_ids: list[str] = Field(max_length=500)
    confirmed: bool


@router.post("/confirm")
async def confirm(
    body: ConfirmIn, request: Request, response: Response, svc: Svc
) -> dict[str, str]:
    """The client confirms exactly the summary they saw (fact ids must match the current state),
    then the intake is submitted once; the link and all sessions stop working."""
    try:
        session = svc.links.session(request.cookies.get(cookie_name(svc)))
    except IntakeError as exc:
        raise _error(exc) from None
    if not body.confirmed:
        raise HTTPException(status_code=422, detail="not_confirmed")
    current = sorted(f.id for f in svc.agent.current_facts(session.case_id))
    if sorted(body.fact_ids) != current:
        raise HTTPException(status_code=409, detail="summary_changed")
    with svc.sessions.begin() as s:
        s.add(
            SummaryConfirmation(
                case_id=session.case_id, invitation_id=session.invitation_id, fact_ids=current
            )
        )
        for f in s.scalars(select(Fact).where(Fact.id.in_(current))):
            if f.status == "proposed":
                f.status = "confirmed"
    try:
        svc.links.submit(request.cookies.get(cookie_name(svc)))
    except IntakeError as exc:
        raise _error(exc) from None
    response.delete_cookie(cookie_name(svc), path="/")
    # brief §1: after confirmation the analysis report is prepared for the lawyer
    if svc.analysis is not None and svc.analysis_jobs is not None:
        report_id = svc.analysis.create(session.case_id, "confirmation")
        try:
            await svc.analysis_jobs.enqueue(report_id)
        except Exception:  # the submission stands; the lawyer can start the analysis again
            _log.exception("report.enqueue_failed", case_id=session.case_id, report_id=report_id)
    return {"status": "submitted"}
