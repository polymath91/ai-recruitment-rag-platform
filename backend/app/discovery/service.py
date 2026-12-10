import asyncio
import logging
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta, timezone
from hashlib import sha256
from threading import Lock
from uuid import uuid4

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from .. import models as core, repository as repo
from ..schemas import JobInput, Status
from ..vault.service import begin_vault_write
from .models import DiscoveryRun, DiscoverySchedule, JobDiscovery, JobObservation, JobSource
from .platforms import job_platforms
from .providers import PROVIDERS, DiscoveryError, PublicHTTP


MISSES_TO_CLOSE = 2
NEW_DAYS = 7
COUNT_FIELDS = ("new", "updated", "previous", "unavailable")
logger = logging.getLogger(__name__)


class DiscoveryBusy(RuntimeError):
    pass


class IdentityConflict(ValueError):
    pass


def timestamp(value):
    return value.replace(tzinfo=timezone.utc) if value else None


def blank_summary():
    return {**dict.fromkeys(COUNT_FIELDS, 0), "sources": [], "errors": []}


def source_info(source):
    return {
        "id": source.id, "provider": source.provider, "board": source.board, "company": source.company,
        "enabled": source.enabled, "last_success": timestamp(source.last_success), "last_error": source.last_error,
    }


def job_fields(job):
    return JobInput.model_validate({key: value for key, value in repo.job_data(job).items() if key in JobInput.model_fields})


def title_matches(db, company, title):
    return [
        job for job in db.scalars(select(core.Job).where(core.Job.company_key == repo.normalized(company)))
        if repo.normalized(job.title) == repo.normalized(title)
    ]


def upsert(db, item, provider, board, source_id, now):
    observation = None
    identity = item.external_id
    if identity:
        observation = db.scalar(select(JobObservation).where(
            JobObservation.provider == provider, JobObservation.board == board, JobObservation.external_id == identity,
        ))
    by_id = db.get(core.Job, observation.job_id) if observation else None
    url = str(item.application_url) if item.application_url else None
    by_url = db.scalar(select(core.Job).where(core.Job.url_key == repo.url_key(url))) if url else None
    if by_id and by_url and by_id.id != by_url.id:
        raise IdentityConflict("Provider ID and application URL belong to different jobs.")
    job = by_id or by_url
    if job is None:
        candidates = title_matches(db, item.company, item.title)
        candidates = [candidate for candidate in candidates if (
            not url and not identity or db.get(JobDiscovery, candidate.id) is None and (not url or not candidate.url_key)
        )]
        if len(candidates) > 1:
            raise IdentityConflict("Several jobs share this company and title. Supply an application URL or provider ID.")
        job = candidates[0] if candidates else None

    result = "previous"
    data = item.model_dump(include=set(JobInput.model_fields))
    data["source"] = item.source or {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby",
                                     "smartrecruiters": "SmartRecruiters", "csv": "CSV import",
                                     "json": "JSON import", "manual": "Manual import"}[provider]
    data["required_skills"] = repo.unique_tags(data["required_skills"])
    required = {repo.normalized(skill) for skill in data["required_skills"]}
    data["preferred_skills"] = [skill for skill in repo.unique_tags(data["preferred_skills"])
                                if repo.normalized(skill) not in required]
    if job is not None:
        existing = job_fields(job)
        data["discovered_on"] = existing.discovered_on
        if source_id is None and not item.source and existing.source:
            data["source"] = existing.source
        for field in ("location", "application_url", "required_skills", "preferred_skills", "experience_requirements",
                      "education_requirements", "minimum_years", "minimum_degree", "work_mode"):
            if data[field] in ("", None, [], "unspecified"):
                data[field] = getattr(existing, field)
        incoming = JobInput.model_validate(data)
        if incoming != existing:
            with db.no_autoflush:
                repo.assign_job(job, incoming, title_key=job.title_key if job.title_key.startswith("discovery:") else None)
            result = "updated"
    else:
        job = core.Job()
        key_data = f"{provider}\n{board}\n{identity or url or repo.normalized(item.title)}"
        repo.assign_job(job, JobInput.model_validate(data), title_key="discovery:" + sha256(key_data.encode()).hexdigest())
        db.add(job)
        db.flush()
        result = "new"

    fields = ("department", "employment_type", "level", "salary", "published_at", "source_updated_at",
              "graduation_min", "graduation_max")
    details = {key: value for key, value in item.model_dump(mode="json", include=set(fields)).items() if value not in (None, "")}
    discovery = db.get(JobDiscovery, job.id)
    platforms = job_platforms(url, item.source)
    if platforms:
        details["platforms"] = sorted(set(platforms) | set(discovery.details.get("platforms", []) if discovery else []))
    if discovery:
        merged = {**discovery.details, **details}
        if result == "previous" and (discovery.details != merged or (source_id is not None and discovery.unavailable)):
            result = "updated"
        discovery.details = merged
        if provider in PROVIDERS or discovery.provider not in PROVIDERS:
            discovery.last_seen = now
        if source_id is not None:
            discovery.unavailable = False
            discovery.provider = provider
    else:
        db.add(JobDiscovery(job_id=job.id, provider=provider, details=details, last_seen=now))
    if identity:
        if observation is None:
            observation = JobObservation(provider=provider, board=board, external_id=identity, job_id=job.id)
            db.add(observation)
        observation.source_id, observation.last_seen, observation.misses = source_id, now, 0
    db.flush()
    return result


def persist_records(db, rows, provider, board, source_id=None, *, checkpoint=None):
    counts = Counter()
    errors = []
    now = core.utc_now()
    for reference, item in rows:
        if checkpoint:
            checkpoint()
        try:
            with db.begin_nested():
                counts[upsert(db, item, provider, board, source_id, now)] += 1
        except (IdentityConflict, IntegrityError) as error:
            reason = str(error) if isinstance(error, IdentityConflict) else "Conflicts with an existing job."
            errors.append(f"Record {reference}: {reason}")
    return counts, errors


def verify_missing(db, source, seen):
    observations = list(db.scalars(select(JobObservation).where(JobObservation.source_id == source.id)))
    affected = set()
    for observation in observations:
        if observation.external_id not in seen:
            observation.misses += 1
            if observation.misses >= MISSES_TO_CLOSE:
                affected.add(observation.job_id)
    if not affected:
        return 0
    recent = set(db.scalars(select(JobObservation.job_id).where(
        JobObservation.job_id.in_(affected), JobObservation.misses < MISSES_TO_CLOSE,
        JobObservation.source_id.is_not(None), JobObservation.provider.in_(PROVIDERS),
    )))
    closed = affected - recent
    if not closed:
        return 0
    return db.execute(update(JobDiscovery).where(
        JobDiscovery.job_id.in_(closed), JobDiscovery.unavailable.is_(False),
    ).values(unavailable=True)).rowcount


def record_run(db, trigger, report):
    run = DiscoveryRun(trigger=trigger, finished_at=core.utc_now(), result=report)
    db.add(run)
    db.flush()
    return {"id": run.id, "trigger": trigger, "finished_at": timestamp(run.finished_at), **report}


class DiscoveryRunner:
    def __init__(self, engine, http_factory=None):
        self.engine = engine
        self.http_factory = http_factory or self.default_http
        self.lock = Lock()
        self.tasks = {}

    @staticmethod
    @contextmanager
    def default_http():
        with httpx.Client(timeout=httpx.Timeout(12, connect=4), follow_redirects=False, trust_env=False,
                          headers={"Accept": "application/json", "User-Agent": "HirePilot/4 public job discovery"}) as client:
            yield PublicHTTP(client)

    @contextmanager
    def exclusive(self):
        if not self.lock.acquire(blocking=False):
            raise DiscoveryBusy("A discovery operation is already running.")
        try:
            yield
        finally:
            self.lock.release()

    def connections(self, source_id, *, fetch):
        with self.exclusive(), self.http_factory() as api:
            return self.run(api, "manual", source_id) if fetch else self.test(api, source_id)

    def test(self, api, source_id):
        with Session(self.engine) as db:
            source = db.get(JobSource, source_id)
            if not source:
                raise LookupError("Source not found.")
            board = source_info(source)
        result = PROVIDERS[board["provider"]].fetch(api, board["board"], board["company"])
        return {"jobs": len(result.jobs), "skipped": result.skipped, "complete": result.complete}

    def enqueue(self, background, source_id=None, *, connection_test=False):
        if not self.lock.acquire(blocking=False):
            raise DiscoveryBusy("A discovery operation is already running.")
        if len(self.tasks) >= 20:
            del self.tasks[next(iter(self.tasks))]
        task_id = uuid4().hex
        self.tasks[task_id] = {"status": "running"}
        background.add_task(self.process_task, task_id, source_id, connection_test)
        return {"task_id": task_id}

    def process_task(self, task_id, source_id, connection_test):
        def progress(done, total, company, found):
            self.tasks[task_id] = {"status": "running", "progress": {
                "done": done, "total": total, "company": company, "found": found,
            }}

        try:
            with self.http_factory() as api:
                result = self.test(api, source_id) if connection_test else self.run(api, "manual", source_id, progress=progress)
            self.tasks[task_id] = {"status": "completed", "result": result}
        except (DiscoveryError, LookupError) as error:
            self.tasks[task_id] = {"status": "failed", "error": str(error)}
        except Exception:
            logger.exception("Job discovery task failed.")
            self.tasks[task_id] = {"status": "failed", "error": "Discovery stopped unexpectedly."}
        finally:
            self.lock.release()

    def fetch_all(self, *, limit=None, checkpoint=None, progress=None):
        with self.exclusive(), self.http_factory() as api:
            if isinstance(api, PublicHTTP):
                api.checkpoint = checkpoint
            return self.run(api, "manual", limit=limit, checkpoint=checkpoint, progress=progress)

    def run(self, api, trigger, source_id=None, *, limit=None, checkpoint=None, progress=None):
        with Session(self.engine) as db:
            query = select(JobSource).order_by(JobSource.id)
            query = query.where(JobSource.id == source_id) if source_id else query.where(JobSource.enabled.is_(True))
            sources = [source_info(source) for source in db.scalars(query.limit(limit + 1) if limit else query)]
        if source_id and not sources:
            raise LookupError("Source not found.")
        report = blank_summary()
        if limit:
            report["limited"] = len(sources) > limit
            sources = sources[:limit]
        for index, config in enumerate(sources):
            if checkpoint:
                checkpoint()
            if progress:
                progress(index, len(sources), config["company"], report["new"] + report["previous"] + report["updated"])
            try:
                result = PROVIDERS[config["provider"]].fetch(api, config["board"], config["company"])
                failure = None
            except DiscoveryError as error:
                result, failure = None, str(error)
            if checkpoint:
                checkpoint()
            with Session(self.engine) as db:
                begin_vault_write(db)
                source = db.get(JobSource, config["id"])
                if source is None:
                    continue
                counts, warnings = Counter(), []
                if result is not None:
                    counts, warnings = persist_records(db, ((i, job) for i, job in enumerate(result.jobs, 1)),
                                                       source.provider, source.board, source.id, checkpoint=checkpoint)
                    if result.complete and not warnings:
                        counts["unavailable"] = verify_missing(db, source, {job.external_id for job in result.jobs})
                        source.last_success = core.utc_now()
                    elif result.limited:
                        source.last_success = core.utc_now()
                        failure = f"Bounded India sample. Skipped {result.skipped + len(warnings)} records."
                    else:
                        failure = f"Incomplete verification. Skipped {result.skipped + len(warnings)} records."
                source.last_error = failure
                summary = {"company": source.company, "id": source.id, "error": failure,
                           "status": "failed" if result is None else "partial" if failure else "success",
                           **{key: counts[key] for key in COUNT_FIELDS}}
                for key in COUNT_FIELDS:
                    report[key] += counts[key]
                report["sources"].append(summary)
                if failure:
                    report["errors"].append(f"{source.company}: {failure}")
                report["errors"].extend(f"{source.company}: {warning}" for warning in warnings[:20])
                db.commit()
        if not report["sources"]:
            return {"id": None, "trigger": trigger, "finished_at": None, **report}
        with Session(self.engine) as db:
            result = record_run(db, trigger, report)
            db.commit()
            return result

    def import_jobs(self, jobs, errors, provider):
        with self.exclusive(), Session(self.engine) as db:
            begin_vault_write(db)
            counts, issues = Counter(), []
            for index, item in jobs:
                board = sha256(repo.normalized(item.company).encode()).hexdigest()[:24]
                tally, rejected = persist_records(db, [(index, item)], provider, board)
                counts.update(tally)
                issues.extend(rejected)
            report = blank_summary()
            report.update({key: counts[key] for key in COUNT_FIELDS})
            report["errors"] = errors + issues
            result = record_run(db, "import", report)
            db.commit()
            return result

    def scheduled(self):
        with Session(self.engine) as db:
            schedule = db.get(DiscoverySchedule, 1)
            if not is_due(schedule, core.utc_now()):
                return
        try:
            with self.exclusive():
                with Session(self.engine) as db:
                    schedule = db.get(DiscoverySchedule, 1)
                    now = core.utc_now()
                    if not is_due(schedule, now):
                        return
                    schedule.next_run = now + timedelta(minutes=schedule.interval_minutes)
                    db.commit()
                with self.http_factory() as api:
                    self.run(api, "scheduled")
        except DiscoveryBusy:
            pass


def is_due(schedule, now):
    return schedule is not None and schedule.enabled and schedule.next_run is not None and schedule.next_run <= now


async def schedule_loop(runner, stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(runner.scheduled)
        except SQLAlchemyError:
            logger.warning("Could not open or update the local discovery schedule.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=15)
        except TimeoutError:
            continue


def apply_action(db, job, action):
    if action in {"dismiss", "restore"}:
        discovery = db.get(JobDiscovery, job.id)
        if discovery is None:
            discovery = JobDiscovery(job_id=job.id, provider="manual", details={}, last_seen=job.created_at)
            db.add(discovery)
        discovery.dismissed = action == "dismiss"
        return
    current = job.application.status
    status = {"save": Status.SAVED, "archive": Status.ARCHIVED, "prepare": Status.PREPARING}[action]
    if status in {Status.SAVED, Status.PREPARING} and current not in {
        Status.DISCOVERED, Status.SAVED, Status.PREPARING, Status.READY, Status.ARCHIVED,
    }:
        raise IdentityConflict("This application has already progressed beyond preparation.")
    if status != current:
        job.application.status = status
        job.application.activities.append(core.Activity(kind="status_changed", previous_status=current, new_status=status))
