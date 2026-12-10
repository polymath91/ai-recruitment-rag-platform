import asyncio
from contextlib import asynccontextmanager
from datetime import date, timedelta, timezone
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import models as m, repository as repo
from .agent.engine import AgentRunner
from .agent.models import AgentPackage, AgentTask
from .agent.tools import expand_role_terms, location_matches
from .agent.routes import router as agent_router
from .application_center.gmail import GmailService, install_log_redaction
from .application_center.models import ApplicationPackage, ApplicationQueueItem, SubmissionAttempt
from .application_center.queue import recover_queue, router as queue_router
from .application_center.routes import router as center_router
from .application_center.workflow import reminder_loop
from .db import Base, make_engine
from .browser_engine import BrowserEngine, DEFAULT_PROFILE
from .browser_routes import router as browser_router
from .discovery.platforms import Platform, job_platforms
from .discovery.providers import level_for
from .discovery.relevance import Ranking, discovery_records, enrollment_check, graduation_check, has_skills, source_job_ids, too_experienced
from .discovery.routes import router as discovery_router
from .discovery.schemas import Level
from .discovery.service import NEW_DAYS, DiscoveryRunner, schedule_loop, title_matches
from .matching import match
from .onboarding import router as onboarding_router
from .resume.routes import router as resume_router
from .resume.models import ResumeEvidenceApproval
from .resume.tailoring import terms_in
from .schemas import ApplicationInput, JobInput, ProfileInput, Status, SUBMITTED_STATUSES, WorkMode
from .security import require_local_action
from .vault.embeddings import Embedder, LocalEmbedder
from .vault.models import VaultDocument
from .vault.routes import router as vault_router


def session_for(request: Request):
    with Session(request.app.state.engine) as session:
        if request.method in {"POST", "PUT", "DELETE"} and session.get_bind().dialect.name == "sqlite":
            # Serialize local writes before reading the state they will replace.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield session


Database = Annotated[Session, Depends(session_for)]


def tracked_job(session: Session, job_id: int):
    job = session.get(m.Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found.")
    return job


def present(job, profile, today):
    data = repo.job_data(job)
    data["match"] = match(data, profile, today)
    return data


def create_app(engine=None, embedder: Embedder | None = None, discovery_http_factory=None, gmail_client_factory=None,
               browser_profile=DEFAULT_PROFILE, *, enable_mock_submission=False):
    if enable_mock_submission and (engine is None or browser_profile == DEFAULT_PROFILE):
        raise ValueError("The mock submission fixture needs an explicit database and separate browser profile.")
    @asynccontextmanager
    async def lifespan(app):
        app.state.engine = engine if engine is not None else make_engine()
        app.state.vault_embedder = embedder if embedder is not None else LocalEmbedder()
        Base.metadata.create_all(app.state.engine)
        with app.state.engine.begin() as conn:
            cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(candidate_application_links)")}
            if cols and "linkedin" not in cols:
                conn.exec_driver_sql("ALTER TABLE candidate_application_links ADD COLUMN linkedin VARCHAR(2048)")
        recover_queue(app.state.engine)
        app.state.discovery = DiscoveryRunner(app.state.engine, discovery_http_factory)
        app.state.agent = AgentRunner(app.state.engine, app.state.vault_embedder, app.state.discovery)
        app.state.agent.recover()
        app.state.gmail = GmailService(app.state.engine, gmail_client_factory)
        app.state.browser = BrowserEngine(browser_profile)
        app.state.mock_submission = enable_mock_submission
        install_log_redaction()
        stop = asyncio.Event()
        task = asyncio.create_task(schedule_loop(app.state.discovery, stop))
        reminders = asyncio.create_task(reminder_loop(app.state.engine, stop))
        try:
            yield
        finally:
            stop.set()
            await app.state.browser.shutdown()
            await asyncio.gather(task, reminders)
            app.state.engine.dispose()

    app = FastAPI(title="HirePilot AI", lifespan=lifespan, docs_url=None, redoc_url=None,
                  dependencies=[Depends(require_local_action)])
    allowed_hosts = ["localhost", "127.0.0.1"]
    if engine is not None:
        allowed_hosts.append("testserver")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
    app.include_router(vault_router)
    app.include_router(resume_router)
    app.include_router(discovery_router)
    app.include_router(center_router)
    app.include_router(queue_router)
    app.include_router(agent_router)
    app.include_router(onboarding_router)
    app.include_router(browser_router)

    @app.get("/api/profile")
    def get_profile(session: Database):
        profile = repo.get_profile(session)
        return repo.profile_data(profile, include_search_preferences=True) if profile else None

    @app.put("/api/profile")
    def put_profile(data: ProfileInput, session: Database):
        profile = repo.save_profile(session, data)
        result = repo.profile_data(profile, include_search_preferences=True)
        session.commit()
        return result

    @app.delete("/api/profile", status_code=204)
    def delete_profile(session: Database):
        profile = repo.get_profile(session)
        if profile:
            session.delete(profile)
            session.commit()
        return Response(status_code=204)

    @app.get("/api/jobs")
    def list_jobs(
        session: Database,
        request: Request,
        q: Annotated[str, Query(max_length=160)] = "",
        location: Annotated[str, Query(max_length=160)] = "",
        status: Status | None = None,
        work_mode: WorkMode | None = None,
        sort: Literal["newest", "oldest", "company", "match", "relevance"] = "newest",
        company: Annotated[str, Query(max_length=200)] = "",
        source: Literal["greenhouse", "lever", "ashby", "smartrecruiters", "manual", "csv", "json"] | None = None,
        platform: Platform | None = None,
        level: Level | None = None,
        max_years: Annotated[float | None, Query(ge=0, le=80)] = None,
        skills: Annotated[str, Query(max_length=360)] = "",
        min_relevance: Annotated[float | None, Query(ge=0, le=100)] = None,
        new_only: bool = False,
        use_preferences: bool = False,
        availability: Literal["all", "open", "unavailable", "dismissed"] = "all",
    ):
        profile = repo.get_profile(session)
        today = date.today()
        saved = repo.profile_data(profile, include_search_preferences=True) if use_preferences and profile else None
        query = repo.jobs_query(q.strip(), location.strip(), status, work_mode)
        if company.strip():
            query = query.where(m.Job.company.icontains(company.strip(), autoescape=True))
        if new_only:
            query = query.where(m.Job.discovered_on.between(today - timedelta(days=NEW_DAYS - 1), today))
        records = list(session.scalars(query))
        metadata = discovery_records(session, [job.id for job in records])
        observed = source_job_ids(session, source)
        ranking = Ranking(session, request.app.state.vault_embedder)
        jobs = []
        for job in records:
            entry = metadata.get(job.id)
            dismissed = bool(entry and entry.dismissed)
            unavailable = bool(entry and entry.unavailable)
            if dismissed != (availability == "dismissed") or (availability == "open" and unavailable) or (
                availability == "unavailable" and not unavailable
            ):
                continue
            if source and (entry.provider if entry else "manual") != source and job.id not in observed:
                continue
            platforms = sorted(set(job_platforms(job.application_url, job.source)) |
                               set(entry.details.get("platforms", []) if entry else []))
            if platform and platform not in platforms:
                continue
            if saved and not preferred_job(job, entry, saved, today):
                continue
            item = present(job, profile, today)
            item["platforms"] = platforms
            if max_years is not None and (item["minimum_years"] is None or item["minimum_years"] > max_years):
                continue
            if not has_skills(item, [part.strip() for part in skills.split(",") if part.strip()]):
                continue
            ranking.evaluate(item, entry, profile)
            if level and item["experience_level"] != level:
                continue
            if min_relevance is not None and (item["relevance"]["score"] is None or item["relevance"]["score"] < min_relevance):
                continue
            jobs.append(item)
        if sort == "oldest":
            jobs.reverse()
        elif sort == "company":
            jobs.sort(key=lambda item: (repo.normalized(item["company"]), repo.normalized(item["title"])))
        elif sort == "match":
            jobs.sort(key=lambda item: item["match"]["score"] or 0, reverse=True)
        elif sort == "relevance":
            jobs.sort(key=lambda item: (item["relevance"]["score"] is not None, item["relevance"]["score"] or 0), reverse=True)
        return jobs

    def save_job(session, job, data):
        try:
            same_identity = job.id is not None and repo.normalized(job.company) == repo.normalized(data.company) and (
                repo.normalized(job.title) == repo.normalized(data.title)
            )
            if not same_identity and any(other.id != job.id for other in title_matches(session, data.company, data.title)):
                raise HTTPException(409, "A job already exists with this company and title or application URL.")
            with session.no_autoflush:
                key = job.title_key if job.title_key and job.title_key.startswith("discovery:") else None
                repo.assign_job(job, data, title_key=key)
                session.add(job)
            session.flush()
            result = present(job, repo.get_profile(session), date.today())
            session.commit()
        except IntegrityError as error:
            session.rollback()
            raise HTTPException(409, "A job already exists with this company and title or application URL.") from error
        return result

    @app.post("/api/jobs", status_code=201)
    def create_job(data: JobInput, session: Database):
        return save_job(session, m.Job(), data)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: int, session: Database, request: Request):
        profile = repo.get_profile(session)
        job = tracked_job(session, job_id)
        record = discovery_records(session, [job_id]).get(job_id)
        return Ranking(session, request.app.state.vault_embedder).evaluate(
            present(job, profile, date.today()), record, profile, detail=True,
        )

    @app.put("/api/jobs/{job_id}")
    def update_job(job_id: int, data: JobInput, session: Database):
        return save_job(session, tracked_job(session, job_id), data)

    @app.delete("/api/jobs/{job_id}", status_code=204)
    def delete_job(job_id: int, session: Database):
        job = tracked_job(session, job_id)
        if session.scalar(select(SubmissionAttempt.id).where(
            SubmissionAttempt.application_id == job.application.id,
            SubmissionAttempt.state.in_(("pending", "uncertain")),
        ).limit(1)) is not None:
            raise HTTPException(409, "Resolve the pending or uncertain submission before deleting this job.")
        session.delete(job)
        session.commit()
        return Response(status_code=204)

    @app.get("/api/applications")
    def list_applications(session: Database):
        return [
            {"id": job.id, "title": job.title, "company": job.company, **repo.application_data(job.application)}
            for job in session.scalars(repo.jobs_query())
        ]

    @app.put("/api/applications/{job_id}")
    def update_application(job_id: int, data: ApplicationInput, session: Database):
        job = tracked_job(session, job_id)
        application = job.application
        previous = application.status
        changes = data.model_dump()
        if data.status in SUBMITTED_STATUSES and not data.applied_on:
            changes["applied_on"] = application.applied_on or date.today()
        if any(getattr(application, key) != value for key, value in changes.items()):
            for key, value in changes.items():
                setattr(application, key, value)
            application.activities.append(m.Activity(
                kind="status_changed" if previous != data.status else "details_updated",
                previous_status=previous, new_status=data.status,
            ))
        result = {"id": job.id, "title": job.title, "company": job.company, **repo.application_data(application)}
        session.commit()
        return result

    @app.get("/api/onboarding")
    def onboarding(session: Database):
        source_types = set(session.scalars(select(VaultDocument.document_type).distinct()))
        return {"profile": repo.get_profile(session) is not None, "resume": "resume" in source_types,
                "project": "project" in source_types,
                "review": session.scalar(select(ResumeEvidenceApproval.evidence_id).limit(1)) is not None}

    @app.get("/api/dashboard")
    def dashboard(request: Request, session: Database):
        jobs = list(session.scalars(repo.jobs_query()))
        profile = repo.get_profile(session)
        today = date.today()
        activity_query = (
            select(m.Activity, m.Job)
            .join(m.Application, m.Application.id == m.Activity.application_id)
            .join(m.Job, m.Job.id == m.Application.job_id)
        )
        recent = session.execute(activity_query.order_by(m.Activity.created_at.desc(), m.Activity.id.desc()).limit(8))
        recent_application = session.execute(activity_query.where(m.Activity.kind != "job_added").order_by(
            m.Activity.created_at.desc(), m.Activity.id.desc()).limit(8)).all()
        interviewed = set(session.scalars(
            select(m.Activity.application_id).where(m.Activity.new_status == Status.INTERVIEW).distinct()
        ))
        discovery = discovery_records(session, [job.id for job in jobs])
        agent_jobs = set(session.scalars(select(AgentPackage.job_id)))
        packages = set(session.scalars(select(ApplicationPackage.application_id)))
        confirmed = set(session.scalars(select(SubmissionAttempt.application_id).where(SubmissionAttempt.state.in_(("sent", "confirmed")))))
        queue = {item.job_id: item for item in session.scalars(select(ApplicationQueueItem))}
        shortlist = session.scalar(select(AgentTask).where(AgentTask.intent["daily"].as_boolean().is_(True),
                                   AgentTask.status.in_(("completed", "partial"))).order_by(AgentTask.id.desc()).limit(1))
        eligible_ids = {item["id"] for item in (shortlist.result or {}).get("jobs", []) if item.get("eligibility") == "met"} if shortlist else set()
        chrome = request.app.state.browser.snapshot()
        running = next((job for job in jobs if job.id == chrome["job_id"] and (chrome["busy"] or chrome["paused"])), None)
        preparing = next((job for job in jobs if job.id in queue and queue[job.id].stage == "preparing_resume"), None)
        def is_strong(job):
            record = discovery.get(job.id)
            check = graduation_check(record.details, profile) if record else None
            enrollment = enrollment_check(job.description, profile)
            data = repo.job_data(job)
            level = (record.details.get("level") if record else None) or level_for(job.title)
            return (not record or not (record.dismissed or record.unavailable)) and all(
                not item or item["status"] == "met" for item in (check, enrollment)
            ) and not too_experienced(level, profile) and match(data, profile, today)["strong"]
        return {
            "total_jobs": len(jobs),
            "eligible_matches": sum(job.id in eligible_ids and not job.application.applied_on and
                                    (job.id not in discovery or not (discovery[job.id].dismissed or discovery[job.id].unavailable)) for job in jobs),
            "strong_matches": sum(is_strong(job) for job in jobs),
            "saved_jobs": sum(job.application.status == Status.SAVED for job in jobs),
            "applications_submitted": sum(job.application.applied_on is not None for job in jobs),
            "prepared_applications": sum(job.id in agent_jobs or job.application.id in packages or job.application.status == Status.READY
                                         or (job.id in queue and queue[job.id].resume_id is not None) for job in jobs),
            "awaiting_review": sum(item.stage == "awaiting_approval" or (item.stage == "needs_user_input" and item.resume_id is not None)
                                    for item in queue.values()),
            "agent_activity": ({"job_id": running.id, "title": running.title, "company": running.company,
                                "action": "Paused" if chrome["paused"] else chrome["action"]} if running else
                               {"job_id": preparing.id, "title": preparing.title, "company": preparing.company,
                                "action": "Preparing resume"} if preparing else None),
            "confirmed_submissions": sum(job.application.applied_on is not None or job.application.id in confirmed for job in jobs),
            "interview_count": sum(job.application.id in interviewed for job in jobs),
            "recent_activity": [
                {"id": entry.id, "job_id": job.id, "title": job.title, "company": job.company, "kind": entry.kind,
                 "status": entry.new_status, "created_at": entry.created_at.replace(tzinfo=timezone.utc)}
                for entry, job in recent
            ],
            "recent_application_activity": [
                {"id": entry.id, "job_id": job.id, "title": job.title, "company": job.company, "kind": entry.kind,
                 "status": entry.new_status, "created_at": entry.created_at.replace(tzinfo=timezone.utc)}
                for entry, job in recent_application
            ],
        }

    return app


def preferred_job(job, entry, saved, today):
    details = entry.details if entry else {}
    if saved["target_roles"]:
        role_terms = expand_role_terms(saved["target_roles"], daily=True)
        searchable = " ".join([job.title, job.description, *(req.value for req in job.requirements)])
        if not terms_in(searchable, role_terms):
            return False
    work_mode = saved["remote_preference"]
    if work_mode != "any" and job.work_mode != work_mode:
        return False
    if saved["preferred_locations"] and not any(
        (place.casefold() == "remote" and job.work_mode == "remote") or location_matches(place, job.location)
        for place in saved["preferred_locations"]
    ):
        return False
    level = details.get("level") or level_for(job.title)
    employment = (details.get("employment_type") or "").casefold().replace("-", " ")
    if saved["job_type"] == "internship" and level != "internship" and "intern" not in employment:
        return False
    if saved["job_type"] == "full_time" and ("full time" not in employment or level == "internship"):
        return False
    if saved["freshness_days"]:
        raw = details.get("published_at")
        published = date.fromisoformat(raw[:10]) if raw else job.discovered_on
        if not today - timedelta(days=saved["freshness_days"] - 1) <= published <= today:
            return False
    if level and level != "internship" and saved["experience_level"] in {"entry", "mid", "senior"}:
        return level == saved["experience_level"]
    return True


app = create_app()
