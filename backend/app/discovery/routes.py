from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models as core, repository as repo
from ..application_center.gmail import GmailError
from ..vault.routes import PrivateJSON, vault_session
from ..vault.service import begin_vault_write
from .models import DiscoveryRun, DiscoverySchedule, JobSource
from . import lead_search
from .providers import DiscoveryError, board_identifier, bulk_rows, normalize
from .schemas import BulkInput, ImportedJob, JobAction, ScheduleInput, SourceInput, SourceUpdate
from .service import (
    NEW_DAYS, DiscoveryBusy, IdentityConflict, apply_action, source_info, timestamp,
)


router = APIRouter(prefix="/api/discovery", tags=["Job discovery"], default_response_class=PrivateJSON)
Database = Annotated[Session, Depends(vault_session)]
DIRECTORY = [
    ("Trackmind", "lever", "trackmind", "Hyderabad technology and AI roles, including occasional internships."),
    ("Drivetrain", "lever", "drivetrain", "Engineering and automation internships, including remote India openings."),
    ("Wayground", "lever", "Wayground", "Software and applied AI in Bengaluru. Check attendance requirements."),
    ("Certa", "ashby", "certa", "India remote software and applied AI. Internship openings vary."),
    ("Meraki Labs", "ashby", "Meraki-Labs", "India startups and applied AI. Many roles are Bengaluru based."),
    ("Redwood Software", "greenhouse", "redwoodsoftware", "Hyderabad software and applied AI. Many listings require experience."),
    ("Truveta", "greenhouse", "truveta", "Hyderabad platform and applied AI. Often experienced roles."),
    ("Bosch Group", "smartrecruiters", "BoschGroup", "India software and engineering. Bounded public posting sample."),
    ("Eurofins", "smartrecruiters", "Eurofins", "India technology and service desk. Bounded public posting sample."),
    ("Hevo Data", "lever", "hevodata", "Bengaluru and Pune backend engineering, including associate roles and internships."),
    ("Merkle Science", "lever", "merklescience", "Bengaluru Python backend and frontend software internships."),
    ("Weekday", "lever", "weekdayworks", "Bengaluru software and startup internships. Check each posting for the hiring employer."),
    ("Instawork", "greenhouse", "instawork", "Bengaluru IT support, robotics, AI and QA internship coverage."),
    ("CloudSEK", "greenhouse", "cloudsek", "Bengaluru product specialist and technical customer support internship coverage."),
    ("Greenland Investment Management", "greenhouse", "greenlandinvestmentmanagement", "Mumbai software development internship coverage."),
    ("QAD", "smartrecruiters", "QADInc", "Mumbai software apprenticeships and Pune technical support. Bounded public posting sample."),
    ("Weave", "ashby", "Weave", "Remote India mobile and Flutter coverage. The verified Flutter role required senior experience."),
    ("Sarvam", "ashby", "sarvam", "India AI engineering. Current public technical openings emphasize experienced roles."),
    ("New Relic", "greenhouse", "newrelic", "Bengaluru technical support. Review experience requirements."),
    ("Figma", "greenhouse", "figma", "Global product roles. India and early career coverage varies."),
    ("Canonical", "greenhouse", "canonical", "Global engineering. Review country restrictions on remote jobs."),
    ("Spotify", "lever", "spotify", "Global openings. Limited coverage for this search."),
]
STARTER_COUNT = 17


def get_source(db, source_id):
    source = db.get(JobSource, source_id)
    if source is None:
        raise HTTPException(404, "Source not found.")
    return source


def run_action(fn):
    try:
        return fn()
    except DiscoveryBusy as error:
        raise HTTPException(409, str(error)) from error
    except LookupError as error:
        raise HTTPException(404, "Source not found.") from error
    except DiscoveryError as error:
        raise HTTPException(502, str(error)) from error


@router.get("/directory")
def directory():
    return [{"company": company, "provider": provider, "board": board, "coverage": coverage,
             "recommended": index < STARTER_COUNT}
            for index, (company, provider, board, coverage) in enumerate(DIRECTORY)]


@router.get("/lead-search")
def lead_search_options(db: Database):
    return {"providers": lead_search.status(), "suggestions": lead_search.suggestions(repo.get_profile(db))}


@router.post("/lead-search")
def search_leads(data: lead_search.LeadSearchInput):
    try:
        return {"leads": lead_search.fetch(data)}
    except DiscoveryError as error:
        raise HTTPException(502, str(error)) from None


@router.post("/gmail-alerts")
def gmail_alerts(data: lead_search.GmailAlertsInput, request: Request):
    try:
        alerts, limited = request.app.state.gmail.job_alerts()
        return {"alerts": alerts, "limited": limited}
    except GmailError as error:
        raise HTTPException(502, str(error)) from None


@router.post("/sources/recommended")
def add_recommended(db: Database):
    return seed_recommended(db)


def seed_recommended(db, *, only_if_empty=False):
    begin_vault_write(db)
    existing = {(row.provider, row.board) for row in db.scalars(select(JobSource))}
    rows = [JobSource(company=company, provider=provider, board=board, enabled=True)
            for company, provider, board, _ in DIRECTORY[:STARTER_COUNT]
            if (provider, board) not in existing and not (only_if_empty and existing)]
    db.add_all(rows)
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, "Job sources changed. Reload and try again.") from None
    return {"added": len(rows), "recommended": STARTER_COUNT}


@router.get("/sources")
def list_sources(db: Database):
    return [source_info(source) for source in db.scalars(select(JobSource).order_by(JobSource.company))]


@router.post("/sources", status_code=201)
def create_source(data: SourceInput, db: Database):
    try:
        token = board_identifier(data.provider, data.board)
    except DiscoveryError as error:
        raise HTTPException(422, str(error)) from error
    source = JobSource(provider=data.provider, board=token, company=data.company, enabled=data.enabled)
    db.add(source)
    try:
        db.commit()
    except IntegrityError as error:
        raise HTTPException(409, "That public board is already configured.") from error
    return source_info(source)


@router.patch("/sources/{source_id}")
def update_source(source_id: int, data: SourceUpdate, db: Database):
    source = get_source(db, source_id)
    source.enabled = data.enabled
    db.commit()
    return source_info(source)


@router.delete("/sources/{source_id}", status_code=204, response_class=Response)
def remove_source(source_id: int, db: Database):
    db.delete(get_source(db, source_id))
    db.commit()
    return Response(status_code=204)


@router.post("/sources/{source_id}/test")
def test_connection(source_id: int, request: Request):
    return run_action(lambda: request.app.state.discovery.connections(source_id, fetch=False))


@router.post("/sources/{source_id}/refresh")
def refresh_source(source_id: int, request: Request):
    return run_action(lambda: request.app.state.discovery.connections(source_id, fetch=True))


@router.post("/refresh")
def refresh_enabled(request: Request):
    return run_action(request.app.state.discovery.fetch_all)


@router.post("/tasks", status_code=202)
def start_task(request: Request, background: BackgroundTasks, source_id: int | None = None, connection_test: bool = False):
    if connection_test and source_id is None:
        raise HTTPException(422, "A connection test requires a source.")
    return run_action(lambda: request.app.state.discovery.enqueue(background, source_id, connection_test=connection_test))


@router.get("/tasks/{task_id}")
def task_status(task_id: str, request: Request):
    result = request.app.state.discovery.tasks.get(task_id)
    if result is None:
        raise HTTPException(404, "Discovery task was not found. Check the source history.")
    return result


@router.post("/import/manual")
def import_manual(data: ImportedJob, request: Request):
    try:
        job = normalize(data.model_dump())
    except (DiscoveryError, ValidationError) as error:
        reason = error.errors(include_input=False)[0]["msg"] if isinstance(error, ValidationError) else str(error)
        raise HTTPException(422, reason) from error
    return run_action(lambda: request.app.state.discovery.import_jobs([(1, job)], [], "manual"))


@router.post("/import/bulk")
def import_bulk(data: BulkInput, request: Request):
    try:
        jobs, errors = bulk_rows(data.format, data.content)
    except DiscoveryError as error:
        raise HTTPException(422, str(error)) from error
    return run_action(lambda: request.app.state.discovery.import_jobs(jobs, errors, data.format))


@router.post("/jobs/{job_id}/action")
def job_action(job_id: int, data: JobAction, db: Database):
    begin_vault_write(db)
    job = db.get(core.Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found.")
    try:
        apply_action(db, job, data.action)
    except IdentityConflict as error:
        raise HTTPException(409, str(error)) from error
    db.commit()
    return {"status": job.application.status}


def schedule_info(schedule):
    return {"enabled": schedule.enabled, "interval_minutes": schedule.interval_minutes,
            "next_run": timestamp(schedule.next_run)} if schedule else {
                "enabled": False, "interval_minutes": 60, "next_run": None,
            }


@router.get("/schedule")
def get_schedule(db: Database):
    return schedule_info(db.get(DiscoverySchedule, 1))


@router.put("/schedule")
def configure_schedule(data: ScheduleInput, db: Database):
    begin_vault_write(db)
    schedule = db.get(DiscoverySchedule, 1)
    if schedule is None:
        schedule = DiscoverySchedule(id=1)
        db.add(schedule)
    schedule.enabled = data.enabled
    schedule.interval_minutes = data.interval_minutes
    schedule.next_run = core.utc_now() + timedelta(minutes=data.interval_minutes) if data.enabled else None
    db.commit()
    return schedule_info(schedule)


@router.get("/overview")
def overview(db: Database):
    runs = list(db.scalars(select(DiscoveryRun).order_by(DiscoveryRun.finished_at.desc(), DiscoveryRun.id.desc()).limit(5)))
    cutoff = date.today() - timedelta(days=NEW_DAYS - 1)
    return {
        "total_jobs": db.scalar(select(func.count()).select_from(core.Job)),
        "new_jobs": db.scalar(select(func.count()).select_from(core.Job).where(core.Job.discovered_on >= cutoff,
                                                                                 core.Job.discovered_on <= date.today())),
        "last_discovery": timestamp(runs[0].finished_at) if runs else None,
        "activity": [{"id": run.id, "trigger": run.trigger, "finished_at": timestamp(run.finished_at), **run.result} for run in runs],
    }
