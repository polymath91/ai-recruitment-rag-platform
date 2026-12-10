import re
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import models as core, repository as repo
from ..agent.tools import ToolError, eligibility, eligible_for_draft, verified_vault_skills, verify_claims
from ..ats_adapters import adapter_for_url
from ..browser_engine import BrowserIssue
from ..browser_portal import FIELDS, REQUIRED, portal_document
from ..browser_routes import ats_candidate_fields, candidate_fields
from ..discovery.models import JobDiscovery
from ..discovery.platforms import NAMES, job_platforms
from ..discovery.providers import DiscoveryError, safe_application_url
from ..discovery.service import apply_action
from ..resume import tailoring
from ..resume.exporting import make_pdf
from ..resume.models import ApplicationResume, ResumeVersion
from ..resume.schemas import GenerateInput as ResumeInput, TargetInput
from ..schemas import Input, Status
from ..vault.routes import PrivateJSON, vault_session
from ..vault.service import begin_vault_write
from .models import ApplicationQueueItem, SubmissionAttempt
from .packages import (approve_package, fingerprint, generate_package, generate_text, get_package, job_and_application,
                       linked_resume, present_package, review_context, sha, validate_pdf)
from .schemas import ApprovalInput, GenerateInput, SubmissionInput
from .screening import build_answer
from .workflow import mark_applied, submit


router = APIRouter(prefix="/api/application-queue", default_response_class=PrivateJSON)
Database = Annotated[Session, Depends(vault_session)]
FIELD_NAMES = (set(FIELDS) - {"resume", "acknowledge", "screening"}) | {"salary", "availability", "authorization", "declarations"}
BUSY = {"preparing_resume", "browser_active"}


class Selection(Input):
    job_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=100)


class QueueMove(Input):
    direction: Literal["up", "down"]


class AnswerEdits(Input):
    revision: str
    values: dict[str, Annotated[str, Field(max_length=2400)]] = Field(max_length=20)
    question: str = Field(default="", max_length=500)
    answer: str = Field(default="", max_length=2400)
    draft_answer: bool = False


class Confirmation(Input):
    revision: str
    confirmed: bool
    resume_revision: int | None = None
    package_token: str | None = None


class RecordInput(Confirmation):
    reference: str = Field(default="", max_length=160)


class ReceiptInput(Input):
    values: dict[str, Annotated[str, Field(max_length=2400)]] = Field(max_length=15)
    resume_sha: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledged: bool


def recover_queue(engine):
    with Session(engine) as db:
        for item in db.scalars(select(ApplicationQueueItem).where(ApplicationQueueItem.stage.in_(BUSY))):
            item.stage, item.attachment = "failed", None
            item.error = "The previous operation was interrupted. Verify the tracker and portal before trying again."
            item.review = {key: value for key, value in item.review.items() if key not in {"manual", "mock"}}
            milestone(item, "Operation interrupted", item.error, "failed")
        db.commit()


def milestone(item, action, result, status="verified", events=()):
    entry = {"id": uuid4().hex, "job_id": item.job_id, "action": action, "result": result, "status": status,
             "at": core.utc_now().isoformat() + "Z"}
    history = {event["id"]: event for event in [*item.review.get("timeline", []), *events, entry]}
    item.review = {**item.review, "timeline": sorted(history.values(), key=lambda event: event["at"])[-64:]}


def in_order(rows):
    def order(row):
        item = row[0]
        position = item.review.get("position")
        return (position is None, position or 0, item.created_at, item.job_id)
    return sorted(rows, key=order)


def queue_item(db, job_id):
    item = db.get(ApplicationQueueItem, job_id)
    if item is None:
        raise HTTPException(404, "Add this job to the application queue first.")
    return item


def check_eligible(db, job, profile):
    record = db.get(JobDiscovery, job.id)
    if not profile or (record and (record.unavailable or record.dismissed)) or not eligible_for_draft(db, job):
        raise HTTPException(409, "This job is unavailable for preparation or already has a submission.")
    verified, _ = verified_vault_skills(db)
    if eligibility(db, job, profile, verified, record)[0] != "met":
        raise HTTPException(409, "This job needs eligibility review before preparation.")


def enqueue_job(db, job):
    item = db.get(ApplicationQueueItem, job.id)
    if item is None:
        item = ApplicationQueueItem(job_id=job.id)
        db.add(item)
        db.flush()
        milestone(item, "Job queued", "Added after eligibility checks.")
    if job.application.status not in {Status.PREPARING, Status.READY}:
        apply_action(db, job, "prepare")
    return item


def stamp(item):
    return fingerprint({"job": item.job_id, "resume": item.resume_id, "changed": item.updated_at, "review": item.review})


def check_stamp(item, data):
    if stamp(item) != data.revision or item.stage in BUSY:
        raise HTTPException(409, "The application review changed or is busy. Reload it first.")


def summary(db, item, job, application):
    submission = item.submission
    if application.applied_on and not submission:
        attempt = db.scalar(select(SubmissionAttempt).where(SubmissionAttempt.application_id == application.id,
            SubmissionAttempt.state.in_(("sent", "confirmed"))).order_by(SubmissionAttempt.id.desc()).limit(1))
        if attempt:
            submission = {"method": attempt.channel, "at": str(attempt.submitted_at),
                          "reference": attempt.provider_message_id}
        else:
            submission = {"method": "existing tracker entry", "at": str(application.applied_on), "reference": None}
    version = db.get(ResumeVersion, item.resume_id) if item.resume_id else None
    source = job_platforms(job.application_url, job.source)
    adapter = adapter_for_url(job.application_url) if job.application_url else None
    return {"id": item.job_id, "company": job.company, "title": job.title,
            "stage": "submitted" if application.applied_on else item.stage, "error": item.error, "submission": submission,
            "platform": NAMES[source[0]] if source else job.source or "Employer website",
            "ats_supported": bool(adapter), "ats_platform": adapter.display_name if adapter else None,
            "eligibility": item.review.get("eligibility", "met"), "resume_status": version.status if version else None,
            "missing": {key: value for key, value in item.review.get("missing", {}).items()
                        if not item.review.get("values", {}).get(key)}, "question_unanswered": bool(item.review.get("question") and not item.review.get("answer")),
            "intervention": item.review.get("intervention"), "timeline": item.review.get("timeline", [])}


def detail(db, job_id, allow_mock):
    job, application = job_and_application(db, job_id)
    item = queue_item(db, job_id)
    review = item.review
    version = db.get(ResumeVersion, item.resume_id) if item.resume_id else None
    package = get_package(db, application)
    package_data = present_package(db, job, application, package) if package and package.resume_id == item.resume_id else None
    return {**summary(db, item, job, application), "application_url": job.application_url, "revision": stamp(item),
            "resume": {"id": version.id, "status": version.status, "revision": version.revision,
                       "sections": {key: [claim["text"] for claim in claims] for key, claims in version.content.items()}} if version else None,
            "eligibility": review.get("eligibility"), "values": review.get("values", {}), "missing": review.get("missing", {}),
            "question": review.get("question", ""), "answer": review.get("answer", ""), "sources": review.get("sources", []),
            "cover": package_data["cover_letter"] if package_data else review.get("cover"),
            "package_token": package_data["review_token"] if package_data else None,
            "browser_result": review.get("browser_result"), "automation_report": review.get("automation_report"),
            "mock_enabled": allow_mock, "mock_review": bool(review.get("mock")), "manual_approved": bool(review.get("manual"))}


@router.get("")
def list_queue(db: Database):
    rows = db.execute(select(ApplicationQueueItem, core.Job, core.Application)
                      .join(core.Job, core.Job.id == ApplicationQueueItem.job_id).join(core.Application)
                      .order_by(ApplicationQueueItem.updated_at.desc(), ApplicationQueueItem.job_id.desc()))
    return [summary(db, item, job, application) for item, job, application in in_order(rows)]


@router.post("/{job_id}/move")
def move_queue_item(job_id: int, data: QueueMove, db: Database):
    begin_vault_write(db)
    rows = in_order(db.execute(select(ApplicationQueueItem).join(core.Application, core.Application.job_id == ApplicationQueueItem.job_id)
                               .where(core.Application.applied_on.is_(None))))
    ids = [row[0].job_id for row in rows]
    if job_id not in ids:
        raise HTTPException(404, "Choose an unsubmitted queue entry.")
    index = ids.index(job_id)
    other = index + (-1 if data.direction == "up" else 1)
    if 0 <= other < len(rows):
        rows[index], rows[other] = rows[other], rows[index]
        for index, (item,) in enumerate(rows):
            item.review = {**item.review, "position": index}
    db.commit()
    return {"job_ids": [row[0].job_id for row in rows]}


@router.delete("/{job_id}", status_code=204)
def remove_queue_item(job_id: int, db: Database):
    begin_vault_write(db)
    item = queue_item(db, job_id)
    _, application = job_and_application(db, job_id)
    if item.stage in BUSY or item.submission or application.applied_on:
        raise HTTPException(409, "Stop active work first. Submitted entries stay in the history.")
    db.delete(item)
    db.commit()


@router.post("")
def add_selected(data: Selection, db: Database):
    begin_vault_write(db)
    profile = repo.get_profile(db)
    chosen = list(dict.fromkeys(data.job_ids))
    for job_id in chosen:
        job, _ = job_and_application(db, job_id)
        check_eligible(db, job, profile)
        enqueue_job(db, job)
    db.commit()
    return {"job_ids": chosen}


@router.get("/{job_id}")
def read_queue_item(job_id: int, request: Request, db: Database):
    return detail(db, job_id, request.app.state.mock_submission)


@router.post("/{job_id}/prepare")
def prepare(job_id: int, request: Request, db: Database, force: bool = False):
    begin_vault_write(db)
    job, _ = job_and_application(db, job_id)
    item = queue_item(db, job_id)
    if item.stage in BUSY or item.stage == "submitted" or db.scalar(select(ApplicationQueueItem.job_id)
            .where(ApplicationQueueItem.stage.in_(BUSY)).limit(1)):
        raise HTTPException(409, "This application is busy or already submitted.")
    profile = repo.get_profile(db)
    check_eligible(db, job, profile)
    version = db.get(ResumeVersion, item.resume_id) if item.resume_id else None
    if (not force and version and version.status != "rejected" and item.stage not in {"failed", "skipped"}
            and review_context(db, job, profile) == item.review.get("context")):
        return detail(db, job_id, request.app.state.mock_submission)
    item.stage, item.error = "preparing_resume", None
    run_id = uuid4().hex
    item.review = {**item.review, "preparing_id": run_id}
    db.commit()
    try:
        profile = repo.get_profile(db)
        target = tailoring.analyze_target(db, TargetInput(job_id=job_id), profile)
        context = review_context(db, job, profile)
        hits, _ = tailoring.suggest_evidence(db, request.app.state.vault_embedder, target)
        one_page = profile.experience_level in {"student", "entry"}
        options = ResumeInput(target=TargetInput(job_id=job_id), one_page=one_page,
                              evidence_ids=[hit["id"] for hit in hits if hit["citation"]["approved"]])
        content, method, explanation = tailoring.create_draft(db, profile, target, options, options.one_page)
        version = ResumeVersion(job_id=job_id, candidate_id=profile.id, context=target, title=f"{job.title} · {job.company}"[:240],
                                template=options.template, one_page=options.one_page, content=content, method=method, explanation=explanation)
        verify_claims(db, version)
        cover, *_ = generate_text(db, job, version, GenerateInput())
        question = next((line[:500] for line in tailoring.meaningful_lines(job.description) if line.endswith("?") and
                         re.match(r"(?:describe|tell|what|how|share|give)\b", line, re.I)), "")
        if not question and target["required"]:
            question = "Describe relevant experience with " + target["required"][0] + "."
        answer = build_answer(db, request.app.state.vault_embedder, question) if question else {}
        values, missing = candidate_fields(db, profile)
        if profile.remote_preference != "any":
            values["work_mode"] = profile.remote_preference
        for field in ("salary", "availability", "authorization", "declarations"):
            missing[field] = "Confirm yourself if the employer requests it."
        db.rollback()
        begin_vault_write(db)
        job, application = job_and_application(db, job_id)
        item = queue_item(db, job_id)
        if item.stage != "preparing_resume" or item.review.get("preparing_id") != run_id:
            raise HTTPException(409, "Resume preparation was cancelled.")
        if review_context(db, job, repo.get_profile(db)) != context:
            raise HTTPException(409, "The profile or vacancy changed during preparation. Start again.")
        db.execute(delete(ApplicationResume).where(ApplicationResume.application_id == application.id))
        if not application.applied_on and application.status == Status.READY:
            application.status = Status.PREPARING
        db.add(version)
        db.flush()
        item.resume_id, item.stage, item.attachment = version.id, "needs_user_input", None
        item.review = {"context": context, "eligibility": "met", "values": values, "missing": missing,
                       "cover": cover, "question": question, "answer": answer.get("answer") or "", "sources": answer.get("sources", []),
                       **{key: item.review[key] for key in ("position", "timeline") if key in item.review},
                       "intervention": "Review and approve the prepared resume. Confirm unknown answers in the application review."}
        milestone(item, "Resume prepared", "Saved the evidence-checked draft.")
        if answer.get("answer"):
            milestone(item, "Screening answer prepared", "Drafted an answer from supporting evidence.")
        db.commit()
    except Exception as error:
        db.rollback()
        begin_vault_write(db)
        item = db.get(ApplicationQueueItem, job_id)
        if item is None or item.stage != "preparing_resume" or item.review.get("preparing_id") != run_id:
            raise HTTPException(409, "Resume preparation was cancelled.") from None
        item.stage = "failed"
        item.error = str(error) if isinstance(error, ToolError) else "Could not prepare this application. Review the profile and eligibility, then retry."
        milestone(item, "Preparation failed", item.error, "failed")
        db.commit()
        if isinstance(error, HTTPException):
            raise
        raise HTTPException(422, item.error) from None
    return detail(db, job_id, request.app.state.mock_submission)


@router.post("/{job_id}/stop")
def stop_preparation(job_id: int, db: Database):
    begin_vault_write(db)
    item = queue_item(db, job_id)
    if item.stage != "preparing_resume":
        raise HTTPException(409, "There is no resume preparation to cancel.")
    item.stage, item.error = "failed", "Resume preparation cancelled. Retry when ready."
    milestone(item, "Preparation cancelled", item.error, "stopped")
    db.commit()
    return {"stage": item.stage}


@router.put("/{job_id}/review")
def edit_review(job_id: int, data: AnswerEdits, request: Request, db: Database):
    generated = None
    if data.draft_answer:
        check_stamp(queue_item(db, job_id), data)
        if len(data.question.strip()) < 3:
            raise HTTPException(422, "Enter the employer's screening question first.")
        generated = build_answer(db, request.app.state.vault_embedder, data.question)
        if not generated["answer"]:
            raise HTTPException(422, generated["reason"])
        db.rollback()
    begin_vault_write(db)
    item = queue_item(db, job_id)
    check_stamp(item, data)
    if not item.resume_id or item.stage in {"submitted", "skipped"}:
        raise HTTPException(409, "Prepare an application first.")
    if not set(data.values) <= FIELD_NAMES or data.values.get("work_mode", "") not in {"", "remote", "hybrid", "onsite"}:
        raise HTTPException(422, "Use verified application fields and supported options.")
    review = {key: value for key, value in item.review.items() if key not in {"manual", "mock", "browser_result"}}
    answer = generated["answer"][:2400] if generated else data.answer
    if generated:
        review["sources"] = generated["sources"]
    elif (review.get("question"), review.get("answer")) != (data.question, answer):
        review["sources"] = []
    review.update(values={k: v for k, v in data.values.items() if v}, question=data.question, answer=answer)
    item.review, item.attachment = review, None
    if generated:
        milestone(item, "Screening answer prepared", "Drafted the employer question from supporting evidence.")
    item.stage = "ready_to_apply" if db.get(ResumeVersion, item.resume_id).status == "approved" else "needs_user_input"
    item.error = None
    db.commit()
    return detail(db, job_id, request.app.state.mock_submission)


@router.post("/{job_id}/approve-resume")
def approve_resume(job_id: int, data: Confirmation, request: Request, db: Database):
    if not data.confirmed:
        raise HTTPException(422, "Review and confirm the resume first.")
    begin_vault_write(db)
    item = queue_item(db, job_id)
    check_stamp(item, data)
    job, application = job_and_application(db, job_id)
    profile = repo.get_profile(db)
    check_eligible(db, job, profile)
    version = db.get(ResumeVersion, item.resume_id) if item.resume_id else None
    if (not version or version.status == "rejected" or version.revision != data.resume_revision
            or review_context(db, job, profile) != item.review.get("context")):
        raise HTTPException(409, "The job, profile, or resume changed. Prepare a new review.")
    try:
        verify_claims(db, version)
    except ToolError as error:
        raise HTTPException(422, str(error)) from error
    if version.status != "approved":
        version.content = tailoring.recheck_claims(db, version.content)
        version.status, version.revision = "approved", version.revision + 1
    link = db.get(ApplicationResume, application.id) or ApplicationResume(application_id=application.id)
    link.version_id = version.id
    db.add(link)
    item.stage, item.error = "ready_to_apply", None
    item.review = {**item.review, "intervention": None}
    milestone(item, "Resume approved", "Approved this resume revision for attachment.")
    db.commit()
    package = get_package(db, application)
    if package is None or package.resume_id != version.id or package.resume_revision != version.revision:
        generate_package(db, job_id, GenerateInput(), request.app.state.vault_embedder)
    return detail(db, job_id, request.app.state.mock_submission)


def verified_resume(db, job, application, item):
    version = linked_resume(db, job, application)
    if item.resume_id != version.id or review_context(db, job, repo.get_profile(db)) != item.review.get("context"):
        raise HTTPException(409, "The job, profile, or attachment changed. Prepare and approve it again.")
    return version


def form_values(item):
    return {**{key: value for key, value in item.review.get("values", {}).items() if key in FIELDS and value},
            **({"screening": item.review["answer"]} if item.review.get("answer") else {})}


def binding(item, version):
    return fingerprint({"job": item.job_id, "resume": version.id, "resume_revision": version.revision,
                        "values": item.review.get("values", {}), "question": item.review.get("question"),
                        "answer": item.review.get("answer"), "context": item.review.get("context")})


def fixture_url(request, job_id, nonce):
    server = request.scope.get("server")
    if not server or not isinstance(server[1], int) or not 0 < server[1] < 65536:
        raise HTTPException(409, "Run the local host to open the synthetic portal.")
    return f"http://127.0.0.1:{server[1]}{router.prefix}/mock/{job_id}/{nonce}"


def require_mock(request):
    if not request.app.state.mock_submission:
        raise HTTPException(404, "Synthetic submission is available only in the isolated fixture.")


def fail_browser(db, job_id, message, browser=None):
    begin_vault_write(db)
    item = queue_item(db, job_id)
    if item.stage == "browser_active":
        item.stage, item.error = "failed", message
        item.attachment = None
        item.review = {key: value for key, value in item.review.items() if key not in {"manual", "mock"}}
        events = [event for event in browser.snapshot()["events"] if event["job_id"] == job_id] if browser else []
        milestone(item, "Browser stopped", message, "failed", events)
    db.commit()


@router.post("/{job_id}/open/{mode}", status_code=202)
def open_application(job_id: int, mode: str, data: Confirmation, request: Request, db: Database):
    if mode not in {"manual", "mock", "apply"} or not data.confirmed:
        raise HTTPException(422, "Confirm opening the chosen application mode.")
    if mode == "mock":
        require_mock(request)
    begin_vault_write(db)
    item = queue_item(db, job_id)
    check_stamp(item, data)
    browser = request.app.state.browser
    state = browser.snapshot()
    if state["paused"]:
        raise HTTPException(409, "Resume or stop manual control before opening a different application.")
    if state["busy"] or db.scalar(select(ApplicationQueueItem.job_id)
            .where(ApplicationQueueItem.stage.in_(BUSY)).limit(1)):
        raise HTTPException(409, "Finish or stop the current operation before starting another.")
    job, application = job_and_application(db, job_id)
    profile = repo.get_profile(db)
    check_eligible(db, job, profile)
    values = {}
    attachment = None
    adapter = None
    candidate_data = None
    if mode == "mock":
        version = verified_resume(db, job, application, item)
        values = form_values(item)
        absent = sorted((REQUIRED | {"current_location"}) - {"resume", "acknowledge"} - values.keys())
        if absent:
            item.stage = "needs_user_input"
            item.review = {**item.review, "intervention": "Supply these local form fields: " + ", ".join(FIELDS[field][0] for field in absent)}
            db.commit()
            raise HTTPException(422, "Complete these local form fields: " + ", ".join(FIELDS[field][0] for field in absent))
        nonce = uuid4().hex
        url = fixture_url(request, job_id, nonce)
        item.attachment = make_pdf(version.content, version.template, version.one_page)
        validate_pdf(item.attachment)
        attachment = {"name": "approved-resume.pdf", "mimeType": "application/pdf", "buffer": item.attachment}
        item.review = {**item.review, "mock": {"nonce": nonce, "binding": binding(item, version),
                       "resume_sha": sha(item.attachment), "approved": False}}
    elif mode == "apply":
        version = verified_resume(db, job, application, item)
        try:
            url = safe_application_url(job.application_url)
        except DiscoveryError:
            url = None
        if not url:
            raise HTTPException(422, "Set a verified official application URL before starting HirePilot automation.")
        adapter = adapter_for_url(url)
        if not adapter:
            raise HTTPException(422, "Automated form filling is not available for this employer website yet. Use Open official page in Chrome to complete it manually.")
        item.attachment = make_pdf(version.content, version.template, version.one_page)
        validate_pdf(item.attachment)
        candidate_slug = re.sub(r"[^a-zA-Z0-9]+", "_", (profile.name if profile else "") or "Candidate").strip("_") or "Candidate"
        company_slug = re.sub(r"[^a-zA-Z0-9]+", "_", job.company or "Application").strip("_") or "Application"
        attachment = {
            "name": f"{candidate_slug}_{company_slug}_Resume.pdf",
            "mimeType": "application/pdf",
            "buffer": item.attachment,
        }
        verified_candidate, _ = ats_candidate_fields(db, profile)
        review_values = {k: str(v) for k, v in (item.review.get("values") or {}).items() if isinstance(v, str) and v.strip()}
        candidate_data = {
            "candidate": verified_candidate,
            "review_values": review_values,
            "question_answer": {"question": item.review.get("question", ""), "answer": item.review.get("answer", "")},
        }
    else:
        if not item.resume_id:
            raise HTTPException(409, "Prepare a draft package before opening the official application page.")
        try:
            url = safe_application_url(job.application_url)
        except DiscoveryError:
            url = None
        if not url:
            raise HTTPException(422, "Set a verified official application URL before opening Chrome.")
    item.stage, item.error = "browser_active", None
    item.review = {**item.review, "intervention": None}
    db.commit()

    async def operate():
        try:
            if mode == "mock":
                message = await browser.fill_application(url, values, attachment)
            elif mode == "apply":
                message = await browser.apply_ats_job(url, adapter, candidate_data, attachment)
            else:
                message = await browser.open_manual_job(url)
            snap = browser.snapshot()
            with Session(request.app.state.engine) as session:
                begin_vault_write(session)
                current = queue_item(session, job_id)
                if current.stage != "browser_active":
                    raise BrowserIssue("This browser operation was cancelled.")
                if mode == "mock":
                    current.stage = "awaiting_approval"
                    intervention = "Review the visible form and approve the isolated test submission."
                    report = current.review.get("automation_report")
                elif mode == "apply":
                    flagged = snap.get("missing") or []
                    current.stage = "needs_user_input" if flagged else "awaiting_approval"
                    intervention = message
                    report = {
                        "url": snap.get("url") or url,
                        "platform": snap.get("platform") or (adapter.display_name if adapter else None),
                        "step": snap.get("step"),
                        "review_status": snap.get("review_status"),
                        "resume_status": snap.get("resume_status"),
                        "fields": snap.get("fields", []),
                        "filled": snap.get("filled", []),
                        "missing": flagged,
                    }
                else:
                    current.stage = "needs_user_input"
                    intervention = "This website is manual. Sign in and complete any challenges in Chrome. Use the reviewed package and confirm only after the portal reports success."
                    report = current.review.get("automation_report")
                next_review = {**current.review, "browser_result": message, "intervention": intervention}
                if report is not None:
                    next_review["automation_report"] = report
                current.review = next_review
                milestone(current, "Application prepared in Chrome" if mode == "apply" else "Application opened", message, events=[
                    event for event in snap["events"] if event["job_id"] == job_id])
                session.commit()
            return message
        except Exception as error:
            with Session(request.app.state.engine) as session:
                message = str(error) if isinstance(error, BrowserIssue) else "Chrome could not finish. Check the window and retry when ready."
                fail_browser(session, job_id, message, browser)
            raise

    action_label = "Apply with HirePilot" if mode == "apply" else "Application browser workflow"
    try:
        browser.start(action_label, operate, job_id=job_id)
    except BrowserIssue as error:
        fail_browser(db, job_id, str(error))
        raise HTTPException(409, str(error)) from error
    return {"stage": "browser_active"}


@router.post("/{job_id}/approve-manual")
def approve_manual(job_id: int, data: Confirmation, request: Request, db: Database):
    if not data.confirmed:
        raise HTTPException(422, "Confirm you reviewed the package and attachment.")
    begin_vault_write(db)
    item = queue_item(db, job_id)
    check_stamp(item, data)
    job, application = job_and_application(db, job_id)
    check_eligible(db, job, repo.get_profile(db))
    version = verified_resume(db, job, application, item)
    package = get_package(db, application)
    if not package:
        raise HTTPException(409, "Prepare the application package first.")
    viewed = present_package(db, job, application, package)
    if viewed["candidate_edited"]:
        raise HTTPException(409, "Use the application composer to approve edited cover letter or email content.")
    if not data.package_token or viewed["review_token"] != data.package_token:
        raise HTTPException(409, "The application package changed. Reload and review it again.")
    approved = approve_package(db, job, application, ApprovalInput(revision=package.revision, review_token=viewed["review_token"],
                                                                  method="portal", acknowledge_edits=True))["approval"]
    begin_vault_write(db)
    item = queue_item(db, job_id)
    check_stamp(item, data)
    item.review = {**item.review, "manual": {"id": approved["id"], "digest": approved["digest"],
                   "key": str(uuid4()), "binding": binding(item, version)}}
    item.stage, item.error = "awaiting_approval", None
    db.commit()
    return detail(db, job_id, request.app.state.mock_submission)


@router.post("/{job_id}/record-manual")
def record_manual(job_id: int, data: RecordInput, request: Request, db: Database):
    if not data.confirmed:
        raise HTTPException(422, "Confirm you already submitted through the official portal.")
    begin_vault_write(db)
    item = queue_item(db, job_id)
    if item.submission:
        return detail(db, job_id, request.app.state.mock_submission)
    check_stamp(item, data)
    job, application = job_and_application(db, job_id)
    version = verified_resume(db, job, application, item)
    approved = item.review.get("manual", {})
    if approved.get("binding") != binding(item, version):
        raise HTTPException(409, "Approve the current package and attachment before recording a submission.")
    def confirm(attempt):
        item.stage = "submitted"
        item.submission = {"method": "manual portal", "at": attempt.submitted_at.isoformat() + "Z", "reference": data.reference or None}
        milestone(item, "Submission confirmed", "You confirmed the portal submission.")
    submit(db, request.app.state.gmail, job_id, SubmissionInput(approval_id=approved["id"], digest=approved["digest"],
           key=UUID(approved["key"]), channel="portal", confirmed=True), write_started=True, on_confirmed=confirm)
    return detail(db, job_id, request.app.state.mock_submission)


@router.post("/{job_id}/reject")
def reject(job_id: int, data: Confirmation, request: Request, db: Database):
    if not data.confirmed:
        raise HTTPException(422, "Confirm skipping this preparation.")
    begin_vault_write(db)
    item = queue_item(db, job_id)
    if stamp(item) != data.revision:
        raise HTTPException(409, "The application review changed. Reload it first.")
    _, application = job_and_application(db, job_id)
    if application.applied_on:
        raise HTTPException(409, "This application is already recorded as submitted.")
    browser = request.app.state.browser
    if item.stage == "browser_active" and browser.snapshot()["job_id"] == job_id:
        browser.control("stop")
    item.stage, item.attachment, item.error = "skipped", None, None
    item.review = {key: value for key, value in item.review.items() if key not in {"manual", "mock"}}
    milestone(item, "Application skipped", "Left the job and its application history intact.")
    db.commit()
    return detail(db, job_id, request.app.state.mock_submission)


@router.post("/{job_id}/approve-test", status_code=202)
def approve_test(job_id: int, data: Confirmation, request: Request, db: Database):
    require_mock(request)
    if not data.confirmed:
        raise HTTPException(422, "Confirm this exact synthetic submission.")
    begin_vault_write(db)
    item = queue_item(db, job_id)
    check_stamp(item, data)
    browser = request.app.state.browser
    session_state = browser.snapshot()
    if session_state["connection"] != "open" or session_state["job_id"] != job_id:
        raise HTTPException(409, "The reviewed Chrome session is gone. Reopen the form and review it again.")
    if (session_state["busy"] or session_state["paused"]
            or db.scalar(select(ApplicationQueueItem.job_id).where(ApplicationQueueItem.stage.in_(BUSY)).limit(1))):
        raise HTTPException(409, "Finish or resume the current browser session before approving.")
    job, application = job_and_application(db, job_id)
    check_eligible(db, job, repo.get_profile(db))
    version = verified_resume(db, job, application, item)
    mock = item.review.get("mock", {})
    if (item.stage != "awaiting_approval" or mock.get("binding") != binding(item, version)
            or not item.attachment or mock.get("resume_sha") != sha(item.attachment)):
        raise HTTPException(409, "Open and review the current synthetic form and attachment again.")
    url = fixture_url(request, job_id, mock["nonce"])
    reference = "HP-TEST-" + uuid4().hex[:12].upper()
    item.review = {**item.review, "mock": {**mock, "approved": True, "reference": reference,
                   "expires": (core.utc_now() + timedelta(minutes=5)).isoformat()}}
    item.stage = "browser_active"
    db.commit()
    values, resume_sha = form_values(item), mock["resume_sha"]

    async def perform():
        try:
            result = await request.app.state.browser.submit_mock_application(url, reference, values, resume_sha)
            with Session(request.app.state.engine) as session:
                current = queue_item(session, job_id)
                current.review = {**current.review, "browser_result": result, "intervention": None}
                session.commit()
            return result
        except Exception as error:
            with Session(request.app.state.engine) as session:
                fail_browser(session, job_id, str(error) if isinstance(error, BrowserIssue) else
                             "Chrome did not verify the local receipt. Review the tracker before retrying.", request.app.state.browser)
            raise

    try:
        request.app.state.browser.start("Confirm synthetic submission", perform, job_id=job_id)
    except BrowserIssue as error:
        fail_browser(db, job_id, str(error))
        raise HTTPException(409, str(error)) from error
    return {"stage": "browser_active"}


def get_mock_item(request, db, job_id, nonce):
    require_mock(request)
    item = queue_item(db, job_id)
    mock = item.review.get("mock", {})
    if mock.get("nonce") != nonce:
        raise HTTPException(404, "The synthetic review is unavailable.")
    return item, mock


@router.get("/mock/{job_id}/{nonce}", response_class=HTMLResponse)
def application_fixture(job_id: int, nonce: str, request: Request, db: Database):
    get_mock_item(request, db, job_id, nonce)
    markup, headers = portal_document(allow_test_submission=True)
    return HTMLResponse(markup, headers={"Content-Security-Policy": headers, "Cache-Control": "no-store"})


@router.post("/mock/{job_id}/{nonce}")
def fixture_receipt(job_id: int, nonce: str, data: ReceiptInput, request: Request, db: Database):
    require_mock(request)
    begin_vault_write(db)
    item, mock = get_mock_item(request, db, job_id, nonce)
    if not data.acknowledged or data.values != form_values(item) or data.resume_sha != mock.get("resume_sha"):
        raise HTTPException(409, "Submitted values or PDF differ from the reviewed application.")
    if item.submission and item.submission["method"] == "local mock portal":
        return {"reference": item.submission["reference"]}
    job, application = job_and_application(db, job_id)
    check_eligible(db, job, repo.get_profile(db))
    version = verified_resume(db, job, application, item)
    if (item.stage != "browser_active" or not mock.get("approved") or mock.get("binding") != binding(item, version)
            or mock.get("expires", "") < core.utc_now().isoformat()):
        raise HTTPException(409, "Specific approval for this synthetic submission is required.")
    item.submission = {"method": "local mock portal", "at": core.utc_now().isoformat() + "Z", "reference": mock["reference"]}
    item.stage, item.attachment = "submitted", None
    milestone(item, "Submission confirmed", "The isolated portal accepted the exact reviewed form and PDF.")
    mark_applied(application)
    db.commit()
    return {"reference": mock["reference"]}
