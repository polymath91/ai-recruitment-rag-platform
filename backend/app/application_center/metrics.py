from collections import Counter, defaultdict
from datetime import date, datetime, time

from fastapi import HTTPException
from sqlalchemy import select

from .. import models as core, repository as repo
from ..discovery.relevance import Ranking, discovery_records
from ..matching import match
from ..schemas import Status
from .models import ApplicationPackage, ApplicationReply, SubmissionAttempt
from .packages import get_drafts, last_approval, fingerprint, review_payload
from .workflow import CLOSED, followup_state


RESPONDED = {Status.RESPONSE, Status.INTERVIEW, Status.OFFER, Status.REJECTED}
PREPARING = {Status.DISCOVERED, Status.SAVED, Status.PREPARING, Status.READY}


def groups(db):
    return list(db.scalars(repo.jobs_query()))


def tracker(db, embedder):
    jobs = groups(db)
    profile = repo.get_profile(db)
    today = date.today()
    ranking = Ranking(db, embedder)
    metadata = discovery_records(db, [job.id for job in jobs])
    packages = {p.application_id: p for p in db.scalars(select(ApplicationPackage))}
    counts = Counter()
    result = []
    for job in jobs:
        application = job.application
        status = application.status
        item = repo.job_data(job)
        item["match"] = match(item, profile, today)
        ranking.evaluate(item, metadata.get(job.id), profile)
        followup = followup_state(application, today)
        due = followup in {"due_today", "overdue"}
        package = packages.get(application.id)
        stage = "preparation" if status in PREPARING and not application.applied_on else "none"
        if package and status not in CLOSED and not application.applied_on:
            stage = "pending_review"
            approval = last_approval(db, package)
            if approval and approval.revision == package.revision:
                try:
                    cover, email = get_drafts(db, package)
                    _, review = review_payload(db, job, application, package, cover, email)
                    if fingerprint(review) == approval.review_token:
                        stage = "approved"
                except HTTPException:
                    pass
        labels = {
            "preparation": stage == "preparation", "pending_review": stage == "pending_review", "approved": stage == "approved",
            "submitted": application.applied_on is not None, "responses": status == Status.RESPONSE,
            "interviews": status == Status.INTERVIEW, "offers": status == Status.OFFER, "rejections": status == Status.REJECTED,
            "followups": due, "archived": status == Status.ARCHIVED,
        }
        counts.update(key for key, enabled in labels.items() if enabled)
        result.append({"id": job.id, "title": job.title, "company": job.company, **repo.application_data(application),
                       "relevance": item["relevance"]["score"], "stage": stage, "due": due, "followup_state": followup})
    keys = ("preparation", "pending_review", "approved", "submitted", "responses", "interviews", "offers", "rejections", "followups", "archived")
    return {"jobs": result, "counts": {key: counts[key] for key in keys}}


def distribution(counts):
    return [{"label": key, "count": value} for key, value in sorted(counts.items(), key=lambda entry: (-entry[1], entry[0].casefold()))]


def analytics(db):
    jobs = [job for job in groups(db) if job.application.applied_on]
    response_times, timings, event_status = defaultdict(list), defaultdict(list), defaultdict(set)
    apps = {job.application.id: job.application for job in jobs}
    if apps:
        for row in db.scalars(select(SubmissionAttempt).where(
            SubmissionAttempt.application_id.in_(apps), SubmissionAttempt.state.in_(("sent", "confirmed")),
            SubmissionAttempt.submitted_at.is_not(None),
        )):
            timings[row.application_id].append(row.submitted_at)
        for row in db.scalars(select(ApplicationReply).where(ApplicationReply.application_id.in_(apps))):
            response_times[row.application_id].append(row.received_at)
            if row.reviewed == "interview":
                event_status[row.application_id].add(Status.INTERVIEW)
            if row.reviewed == "rejection":
                event_status[row.application_id].add(Status.REJECTED)
        for row in db.scalars(select(core.Activity).where(
            core.Activity.application_id.in_(apps), core.Activity.kind == "status_changed",
        )):
            event_status[row.application_id].add(row.new_status)
            if row.new_status in RESPONDED:
                response_times[row.application_id].append(row.created_at)

    submitted = len(jobs)
    records = Counter()
    intervals = []
    for app_id, application in apps.items():
        statuses = event_status[app_id] | {application.status}
        records["responses"] += bool(response_times[app_id] or statuses & RESPONDED)
        records["interviews"] += Status.INTERVIEW in statuses
        records["rejections"] += Status.REJECTED in statuses
        start = min(timings[app_id], default=datetime.combine(application.applied_on, time.min))
        after = [entry for entry in response_times[app_id] if entry >= start]
        if after:
            intervals.append((min(after) - start).total_seconds() / 86400)
        records["followups_due"] += bool(application.follow_up_on and application.follow_up_on <= date.today()
                                         and application.status not in CLOSED)
    return {
        "total": submitted, "counts": {key: records[key] for key in ("responses", "interviews", "rejections", "followups_due")},
        "response_rate": round(100 * records["responses"] / submitted, 1) if submitted else None,
        "interview_rate": round(100 * records["interviews"] / submitted, 1) if submitted else None,
        "rejection_rate": round(100 * records["rejections"] / submitted, 1) if submitted else None,
        "average_response_days": round(sum(intervals) / len(intervals), 1) if len(intervals) >= 2 else None,
        "timed_responses": len(intervals),
        "by_role": distribution(Counter(job.title for job in jobs)),
        "by_company": distribution(Counter(job.company for job in jobs)),
        "by_source": distribution(Counter(job.source or "Unspecified" for job in jobs)),
        "over_time": [{"label": month, "count": count}
                      for month, count in sorted(Counter(job.application.applied_on.strftime("%Y-%m") for job in jobs).items())],
    }
