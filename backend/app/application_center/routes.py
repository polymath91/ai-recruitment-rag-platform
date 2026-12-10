from datetime import date
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models as core, repository as repo
from ..vault.routes import PrivateJSON, provider, vault_session
from ..vault.service import begin_vault_write
from ..vault.embeddings import Embedder
from ..resume.exporting import make_pdf
from .gmail import GmailError, ROUTE
from .metrics import analytics, tracker
from .models import (
    ApplicationApproval, ApplicationReply, CandidateLinks, FollowUpEvent, FollowUpSettings, SubmissionAttempt,
)
from .packages import (
    approve_package, cover_bytes, generate_package, get_drafts, get_package, job_and_application, present_package,
    save_drafts, verified_approval, review_payload, last_approval, validate_pdf, fingerprint,
)
from .schemas import (
    ApprovalInput, DraftInput, FollowUpInput, GenerateInput, LinksInput, Permission, ReconcileInput,
    ReminderInput, ReplyReview, ScreeningInput, SubmissionInput,
)
from .screening import build_answer
from .workflow import attempt_info, email_message, followup, followup_info, followup_state, reconcile, review_reply, submit, sync_replies


router = APIRouter(prefix="/api/application-center", tags=["Application Center"],
                   default_response_class=PrivateJSON)
Database = Annotated[Session, Depends(vault_session)]
EmbeddingProvider = Annotated[Embedder, Depends(provider)]
OAUTH_COOKIE = "hirepilot_gmail_state"


@router.post("/{job_id}/screening-answer")
def screening_answer(job_id: int, data: ScreeningInput, db: Database, embedder: EmbeddingProvider):
    job_and_application(db, job_id)
    return build_answer(db, embedder, data.question)


@router.get("")
def list_applications(db: Database, embedder: EmbeddingProvider):
    return tracker(db, embedder)


@router.get("/analytics")
def application_analytics(db: Database):
    return analytics(db)


@router.get("/profile-links")
def profile_links(db: Database):
    profile = repo.get_profile(db)
    links = db.get(CandidateLinks, profile.id) if profile else None
    return {"portfolio": links.portfolio if links else None, "github": links.github if links else None,
            "linkedin": links.linkedin if links else None, "has_profile": profile is not None}


@router.put("/profile-links")
def update_profile_links(data: LinksInput, db: Database):
    begin_vault_write(db)
    profile = repo.get_profile(db)
    if not profile:
        raise HTTPException(409, "Save the candidate profile first.")
    links = db.get(CandidateLinks, profile.id)
    if links is None:
        links = CandidateLinks(profile_id=profile.id)
        db.add(links)
    links.portfolio = str(data.portfolio) if data.portfolio else None
    links.github = str(data.github) if data.github else None
    links.linkedin = str(data.linkedin) if data.linkedin else None
    db.commit()
    return profile_links(db)


@router.get("/reminders")
def reminder_preferences(db: Database):
    value = db.get(FollowUpSettings, 1)
    return {"enabled": bool(value and value.enabled)}


@router.put("/reminders")
def set_reminders(data: ReminderInput, db: Database):
    begin_vault_write(db)
    settings = db.get(FollowUpSettings, 1)
    if not settings:
        settings = FollowUpSettings(id=1)
        db.add(settings)
    settings.enabled = data.enabled
    db.commit()
    return {"enabled": data.enabled}


@router.get("/gmail")
def gmail_status(request: Request, db: Database):
    return request.app.state.gmail.status(db)


@router.get("/gmail/connect", response_class=RedirectResponse)
def gmail_connect(permission: Permission, request: Request):
    try:
        url, state = request.app.state.gmail.begin(permission)
    except GmailError as error:
        raise HTTPException(409, str(error)) from error
    result = RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    result.set_cookie(OAUTH_COOKIE, state, max_age=600, httponly=True, samesite="lax", path=ROUTE)
    return result


@router.get("/gmail/callback", response_class=RedirectResponse)
def gmail_callback(request: Request, state: str = "", code: str = "", error: str = "",
                   cookie: Annotated[str | None, Cookie(alias=OAUTH_COOKIE)] = None):
    gmail = request.app.state.gmail
    try:
        gmail.complete(state, cookie, code, denied=bool(error))
        outcome = "connected"
    except GmailError:
        outcome = "error"
    response = RedirectResponse(gmail.settings_url(outcome), status_code=303,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.delete_cookie(OAUTH_COOKIE, path=ROUTE)
    return response


@router.delete("/gmail")
def gmail_disconnect(request: Request):
    return {"revoked": request.app.state.gmail.disconnect()}


@router.get("/{job_id}")
def application_package(job_id: int, db: Database):
    job, application = job_and_application(db, job_id)
    package = get_package(db, application)
    attempts = list(db.scalars(select(SubmissionAttempt).where(
        SubmissionAttempt.application_id == application.id,
    ).order_by(SubmissionAttempt.created_at.desc(), SubmissionAttempt.id.desc())))
    replies = list(db.scalars(select(ApplicationReply).where(
        ApplicationReply.application_id == application.id,
    ).order_by(ApplicationReply.received_at.desc())))
    followups = list(db.scalars(select(FollowUpEvent).where(
        FollowUpEvent.application_id == application.id,
    ).order_by(FollowUpEvent.created_at.desc(), FollowUpEvent.id.desc())))
    approvals = list(db.scalars(select(ApplicationApproval).where(
        ApplicationApproval.package_id == package.id,
    ).order_by(ApplicationApproval.id.desc()))) if package else []
    active = present_package(db, job, application, package)
    timeline = [
        {"id": "status:" + str(entry.id), "type": entry.kind, "status": entry.new_status, "at": entry.created_at}
        for entry in sorted(application.activities, key=lambda item: (item.created_at, item.id), reverse=True)
    ]
    timeline.extend({"id": "approval:" + str(row.id), "type": "approval", "status": row.snapshot["method"], "at": row.created_at}
                    for row in approvals)
    timeline.extend({"id": "submission:" + str(row.id), "type": "submission", "status": attempt_info(row)["state"], "at": row.updated_at}
                    for row in attempts)
    timeline.extend({"id": "reply:" + str(row.id), "type": "reply", "status": row.reviewed or row.detected,
                     "at": row.reviewed_at or row.received_at} for row in replies)
    timeline.extend({"id": "followup:" + str(row.id), "type": "follow up", "status": row.kind, "at": row.created_at}
                    for row in followups)
    timeline.sort(key=lambda entry: entry["at"], reverse=True)
    return {
        "job_id": job.id, "title": job.title, "company": job.company, "application_url": job.application_url,
        "tracker": repo.application_data(application), "followup_state": followup_state(application, date.today()),
        "package": active, "attempts": [attempt_info(row) for row in attempts],
        "replies": [{key: getattr(row, key) for key in ("id", "sender", "subject", "detected", "reviewed", "received_at")}
                    for row in replies],
        "followups": [followup_info(row) for row in followups], "timeline": timeline,
    }


@router.post("/{job_id}/generate")
def generate(job_id: int, data: GenerateInput, db: Database, embedder: EmbeddingProvider):
    return generate_package(db, job_id, data, embedder)


@router.put("/{job_id}/draft")
def save_draft(job_id: int, data: DraftInput, db: Database):
    begin_vault_write(db)
    job, application = job_and_application(db, job_id)
    return save_drafts(db, job, application, data)


@router.post("/{job_id}/approve")
def approve(job_id: int, data: ApprovalInput, db: Database):
    begin_vault_write(db)
    job, application = job_and_application(db, job_id)
    return approve_package(db, job, application, data)


def attachment_response(data, filename, content_type):
    return Response(data, media_type=content_type, headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename),
                    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/{job_id}/export/{kind}", response_class=Response)
def export(job_id: int, kind: Literal["pdf", "docx", "txt", "eml", "resume_pdf", "approved_cover", "resume_preview"], db: Database):
    job, application = job_and_application(db, job_id)
    package = get_package(db, application)
    if not package:
        raise HTTPException(404, "Generate an application package first.")
    if kind == "resume_preview":
        cover, email = get_drafts(db, package)
        resume, payload = review_payload(db, job, application, package, cover, email)
        approval = last_approval(db, package)
        if approval is not None and approval.review_token == fingerprint(payload):
            data = verified_approval(db, job, application).resume_pdf
        else:
            data = make_pdf(resume.content, resume.template, resume.one_page)
        validate_pdf(data)
        return Response(data, media_type="application/pdf", headers={"Cache-Control": "no-store",
            "Content-Disposition": "inline; filename*=UTF-8''" + quote(payload["resume_name"]),
            "X-Content-Type-Options": "nosniff"})
    if kind in {"eml", "resume_pdf", "approved_cover"}:
        approval = verified_approval(db, job, application)
        if kind == "resume_pdf":
            return attachment_response(approval.resume_pdf, approval.snapshot["resume_name"], "application/pdf")
        if kind == "approved_cover":
            if not approval.cover_pdf:
                raise HTTPException(404, "The approved package does not attach a cover letter.")
            return attachment_response(approval.cover_pdf, approval.snapshot["cover_name"], "application/pdf")
        if approval.snapshot["method"] != "email":
            raise HTTPException(409, "Approve the email method before exporting an EML.")
        return attachment_response(email_message(approval, str(uuid4())), f"HirePilot_Application_{job_id}.eml", "message/rfc822")
    cover, _ = get_drafts(db, package)
    types = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "txt": "text/plain"}
    return attachment_response(cover_bytes(cover.text, kind), f"HirePilot_Cover_Letter_{job_id}.{kind}", types[kind])


@router.post("/{job_id}/submit")
def submit_application(job_id: int, data: SubmissionInput, request: Request, db: Database):
    return submit(db, request.app.state.gmail, job_id, data)


@router.post("/{job_id}/attempts/{attempt_id}/reconcile")
def reconcile_attempt(job_id: int, attempt_id: int, data: ReconcileInput, db: Database):
    return reconcile(db, job_id, attempt_id, data)


@router.post("/{job_id}/replies/sync")
def check_replies(job_id: int, request: Request, db: Database):
    return sync_replies(db, request.app.state.gmail, job_id)


@router.put("/{job_id}/replies/{reply_id}")
def correct_reply(job_id: int, reply_id: int, data: ReplyReview, db: Database):
    begin_vault_write(db)
    _, application = job_and_application(db, job_id)
    reply = db.get(ApplicationReply, reply_id)
    if not reply or reply.application_id != application.id:
        raise HTTPException(404, "Application reply not found.")
    review_reply(db, application, reply, data)
    return {"classification": reply.reviewed}


@router.post("/{job_id}/follow-up")
def apply_followup(job_id: int, data: FollowUpInput, db: Database):
    begin_vault_write(db)
    job, application = job_and_application(db, job_id)
    return followup(db, job, application, data)
