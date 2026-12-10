from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator

from . import repository as repo
from .application_center.models import CandidateLinks
from .application_center.packages import job_and_application, linked_resume
from .application_center.screening import build_answer
from .browser_engine import BrowserIssue
from .browser_portal import FIELDS, portal_document
from .discovery.platforms import search_links
from .resume.exporting import make_pdf
from .resume.tailoring import DEGREES
from .schemas import Input
from .vault.routes import PrivateJSON, vault_session


router = APIRouter(prefix="/api/browser", default_response_class=PrivateJSON)
Platform = Literal["linkedin", "naukri", "indeed", "internshala"]


class BrowserCommand(Input):
    request_id: UUID
    action: Literal["launch", "close", "restart", "platform", "demo", "open_mock", "inspect", "screenshot", "fill",
                    "select", "check", "upload", "scroll", "review", "back"]
    platform: Platform | None = None
    use_preferences: bool = False
    field: Annotated[str, Field(max_length=30)] | None = None
    value: Annotated[StrictStr, Field(max_length=2400)] | StrictBool | StrictInt | None = None
    highlight: bool = False
    approved_job_id: Annotated[int, Field(gt=0)] | None = None
    confirm_private_upload: bool = False

    @model_validator(mode="after")
    def action_arguments(self):
        if self.action == "platform" and not self.platform:
            raise ValueError("Choose an official platform.")
        if self.action in {"fill", "select", "check", "upload"} and self.field not in FIELDS:
            raise ValueError("Specify a mapped local form field.")
        if self.action in {"fill", "select"} and not isinstance(self.value, str):
            raise ValueError("This action needs a text value.")
        if self.action == "check" and type(self.value) is not bool:
            raise ValueError("Specify whether the box should be checked.")
        if self.action == "scroll" and (type(self.value) is not int or not -1600 <= self.value <= 1600):
            raise ValueError("Scroll by at most 1600 pixels.")
        if self.approved_job_id and (self.action != "upload" or not self.confirm_private_upload):
            raise ValueError("Confirm the approved resume upload to the local sandbox.")
        return self


class CandidatePreview(Input):
    question: Annotated[str, Field(max_length=500)] = ""


@router.get("/mock", response_class=HTMLResponse)
def mock_portal():
    markup, policy = portal_document()
    return HTMLResponse(markup, headers={"Content-Security-Policy": policy, "Cache-Control": "no-store"})


@router.get("")
def browser_status(request: Request, live: bool = False):
    browser = request.app.state.browser
    if live:
        browser.request_preview()
    return browser.snapshot()


@router.get("/platform-searches")
def platform_searches(db=Depends(vault_session)):
    return search_links(repo.get_profile(db))


@router.get("/preview/{frame}")
def preview(frame: UUID, request: Request):
    image = request.app.state.browser.frame_bytes(frame.hex)
    if image is None:
        raise HTTPException(404, "The preview is no longer available.")
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/control/{action}")
def browser_control(action: Literal["pause", "resume", "stop", "takeover", "focus"], request: Request):
    browser = request.app.state.browser
    if action == "focus":
        if not browser.request_preview(focus=True):
            raise HTTPException(409, "Chrome is unavailable or refreshing. Try again shortly.")
    else:
        try:
            browser.control(action)
        except BrowserIssue as error:
            raise HTTPException(409, str(error)) from error
    return browser.snapshot()


@router.post("/commands", status_code=202)
def browser_command(data: BrowserCommand, request: Request, session=Depends(vault_session)):
    engine = request.app.state.browser
    action, upload = data.action, None
    target = search_links(repo.get_profile(session)).get(data.platform) if action == "platform" and data.use_preferences else None
    if data.approved_job_id:
        # Load only an approved attachment for the requested job. No caller-supplied file paths.
        job, application = job_and_application(session, data.approved_job_id)
        version = linked_resume(session, job, application)
        upload = {"name": "approved-resume.pdf", "mimeType": "application/pdf",
                  "buffer": make_pdf(version.content, version.template, version.one_page)}

    async def perform():
        if action in {"launch", "close", "restart"}:
            return await getattr(engine, action)()
        if action == "platform":
            return await engine.open_platform(data.platform, search_url=target)
        if action in {"open_mock", "demo"}:
            # ASGI listener port, never an origin or URL supplied by the browser client.
            server = request.scope.get("server")
            if not server or not isinstance(server[1], int) or not 0 < server[1] < 65536:
                raise BrowserIssue("Start the local backend to run this demonstration.")
            url = f"http://127.0.0.1:{server[1]}/api/browser/mock"
            return await (engine.demo(url, data.highlight) if action == "demo" else engine.open_mock(url))
        return await engine.action(action, data.field, data.value, highlight=data.highlight, upload=upload)

    try:
        started = engine.start(action, perform, request_id=str(data.request_id), lifecycle=action in {"close", "restart"})
    except BrowserIssue as error:
        raise HTTPException(409, str(error)) from error
    return {"started": started}


@router.post("/candidate/{job_id}")
def candidate_preview(job_id: int, data: CandidatePreview, request: Request, db=Depends(vault_session)):
    job, application = job_and_application(db, job_id)
    profile = repo.get_profile(db)
    values, review = candidate_fields(db, profile)
    answer = build_answer(db, request.app.state.vault_embedder, data.question) if data.question else None
    try:
        resume = linked_resume(db, job, application)
        attachment = {"id": resume.id, "title": resume.title}
    except HTTPException as error:
        attachment = None
        review["resume"] = error.detail
    return {"values": values, "review": review, "resume": attachment, "screening": answer, "application_url": job.application_url}


def candidate_fields(db, profile):
    values, review = {}, {}
    if profile:
        links = db.get(CandidateLinks, profile.id)
        values = {"name": profile.name, "email": profile.email, "phone": profile.phone,
                  "education": "; ".join(f"{DEGREES[row.degree]} · {row.field} · {row.institution}" for row in profile.education),
                  "experience": "; ".join(f"{row.title} at {row.organization} ({row.start_date} to {row.end_date or 'Present'})"
                                          for row in profile.experience),
                  "skills": ", ".join(skill.name for skill in profile.skills),
                  "portfolio": links.portfolio if links else None, "github": links.github if links else None}
        years = {item.graduation_year for item in profile.education if item.graduation_year is not None}
        if len(years) == 1:
            values["graduation"] = str(next(iter(years)))
        elif len(years) > 1:
            review["graduation"] = "Multiple graduation years are recorded. Choose the one requested by the form."
    for key in ("name", "email", "phone", "education", "graduation", "experience", "skills", "portfolio", "github"):
        if not values.get(key):
            review.setdefault(key, "No value is recorded. Review manually.")
    review["current_location"] = "Enter your current location. A preferred job location is not your current address."
    return {key: value for key, value in values.items() if value}, review


def ats_candidate_fields(db, profile):
    values, review = candidate_fields(db, profile)
    if profile:
        links = db.get(CandidateLinks, profile.id)
        active_company = next(
            (row.organization for row in profile.experience if row.kind == "employment" and row.end_date is None and row.organization),
            None,
        )
        institutions = [row.institution for row in profile.education if row.institution]
        extra = {
            "linkedin": links.linkedin if links else None,
            "current_company": active_company,
            "institution": institutions[0] if len(institutions) == 1 else None,
        }
        values.update({key: value for key, value in extra.items() if value})
    return values, review
