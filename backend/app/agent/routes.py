
from datetime import timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select

from .. import models as core, repository as repo
from ..application_center.packages import review_context
from ..discovery.routes import seed_recommended
from ..application_center.queue import check_eligible, enqueue_job
from ..resume.tailoring import quality
from ..resume.models import ResumeVersion
from ..vault.routes import PrivateJSON, vault_session
from ..vault.service import begin_vault_write
from .engine import events_for, validate_plan
from .models import AgentPackage, AgentTask
from .planning import PlanningError, TEMPLATES, interpret, plan_for
from .schemas import BatchRequest, Budget, ExecuteInput, Intent, PlanRequest
from .tools import REGISTRY, ToolError, verify_claims


router = APIRouter(prefix="/api/agent", tags=["AI Agent"], default_response_class=PrivateJSON)
DAILY_ROLES = ["Applied AI", "Generative AI", "AI Agent Development", "Python Development", "Flutter Development",
               "Software Engineering", "Full-Stack Development", "Backend Development", "Application Support", "Technical Support"]


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value else None


def summary(task):
    return {"id": task.id, "goal": task.goal, "status": task.status, "provider": task.provider,
            "created_at": utc(task.created_at), "elapsed_ms": task.elapsed_ms}


def find_task(db, task_id):
    task = db.get(AgentTask, task_id)
    if task is None:
        raise HTTPException(404, "Agent task not found.")
    return task


def detail(db, task):
    plan = []
    for step in task.plan:
        tool = REGISTRY[step["tool"]]
        plan.append({**step, "description": tool.description, "effect": tool.effect,
                     "permission": tool.permission, "timeout": tool.timeout})
    return {**summary(task), "notice": task.notice, "intent": task.intent, "plan": plan,
            "budget": task.budget, "retries_used": task.retries_used, "approved_at": utc(task.approved_at),
            "cancel_requested": task.cancel_requested, "result": task.result,
            "events": [{"id": event.id, "task_id": event.task_id, "step_id": event.step_id, "tool": event.tool,
                        "status": event.status, "output": event.output, "error": event.error,
                        "duration_ms": event.duration_ms, "verified": event.verified, "at": utc(event.created_at)}
                       for event in events_for(db, task.id)]}


@router.get("/templates")
def templates():
    return {"commands": TEMPLATES}


@router.get("/tasks")
def list_tasks(db=Depends(vault_session)):
    return [summary(task) for task in db.scalars(select(AgentTask).order_by(AgentTask.id.desc()).limit(40))]


@router.post("/tasks", status_code=201)
def create_task(data: PlanRequest, db=Depends(vault_session)):
    try:
        intent, provider, notice = interpret(data)
        plan = plan_for(intent)
        validate_plan(plan, intent, data.budget)
    except (PlanningError, ToolError) as error:
        raise HTTPException(422, str(error)) from None
    except ValidationError:
        raise HTTPException(422, "The goal could not be translated into validated workflow arguments.") from None
    task = AgentTask(goal=data.goal, intent=intent.model_dump(mode="json"), provider=provider,
                     notice=notice, plan=[step.model_dump(mode="json") for step in plan],
                     budget=data.budget.model_dump())
    db.add(task)
    db.commit()
    return detail(db, task)


@router.get("/tasks/{task_id}")
def read_task(task_id: int, request: Request, db=Depends(vault_session)):
    return {**detail(db, find_task(db, task_id)), "progress": request.app.state.agent.progress.get(task_id)}


def latest_daily(db):
    return db.scalar(select(AgentTask).where(AgentTask.intent["daily"].as_boolean().is_(True)).order_by(AgentTask.id.desc()).limit(1))


@router.get("/daily-search")
def daily_status(request: Request, db=Depends(vault_session)):
    task = latest_daily(db)
    profile = repo.get_profile(db)
    saved = repo.profile_data(profile, include_search_preferences=True) if profile else {}
    return {"task": {**detail(db, task), "progress": request.app.state.agent.progress.get(task.id)} if task else None,
            "freshness_hours": (saved.get("freshness_days") or 0) * 24}


@router.post("/daily-search", status_code=202)
def start_daily(request: Request, background: BackgroundTasks, db=Depends(vault_session)):
    runner = request.app.state.agent
    existing = latest_daily(db)
    if existing and existing.status in {"queued", "running"}:
        return {"id": existing.id, "status": existing.status}
    seed_recommended(db, only_if_empty=True)
    profile = repo.get_profile(db)
    saved = repo.profile_data(profile, include_search_preferences=True) if profile else {}
    roles = [value[:100] for value in saved.get("target_roles", [])] or DAILY_ROLES
    raw_locations = [value[:100] for value in saved.get("preferred_locations", [])]
    has_remote_location = any(value.casefold() == "remote" for value in raw_locations)
    locations = [value for value in raw_locations if value.casefold() != "remote"]
    level = saved.get("experience_level")
    work = saved.get("remote_preference", "any")
    remote = work in {"any", "remote"} or (work == "any" and has_remote_location)
    if not locations and not (has_remote_location and remote):
        locations = ["Hyderabad", "India"]
    job_type = saved.get("job_type", "any")
    intent = Intent(workflow="discover", daily=True, roles=roles, locations=locations,
                    remote=remote, work_mode=work, job_type=job_type,
                    level=level if level in {"mid", "senior"} else None, count=100,
                    prohibited_actions=["send_email", "submit_application"])
    budget = Budget()
    plan = plan_for(intent)
    validate_plan(plan, intent, budget)
    task = AgentTask(goal="Daily job search using saved preferences", intent=intent.model_dump(mode="json"), provider="deterministic",
                     plan=[step.model_dump(mode="json") for step in plan], budget=budget.model_dump())
    db.add(task)
    db.commit()
    runner.queue(task.id, retry=False)
    background.add_task(runner.run, task.id)
    return {"id": task.id, "status": "queued"}


@router.post("/tasks/{task_id}/prepare-selected", status_code=201)
def prepare_selected(task_id: int, data: BatchRequest, db=Depends(vault_session)):
    source = find_task(db, task_id)
    if source.status not in {"completed", "partial"}:
        raise HTTPException(409, "Complete the job search before selecting a batch.")
    eligible = {job["id"] for job in source.result.get("jobs", []) if job.get("eligibility") == "met"}
    already_prepared = {int(key) for key in source.result.get("packages", {})}
    chosen = list(dict.fromkeys(data.job_ids))
    if not set(chosen) <= eligible - already_prepared:
        raise HTTPException(422, "Select eligible jobs from this result that do not already have a package.")
    intent = Intent(workflow="batch", job_ids=chosen, count=len(chosen),
                    prohibited_actions=["send_email", "submit_application"])
    plan = plan_for(intent)
    try:
        validate_plan(plan, intent, data.budget)
    except ToolError as error:
        raise HTTPException(422, str(error)) from None
    task = AgentTask(goal=f"Prepare local drafts for {len(chosen)} jobs selected from search #{source.id}.",
                     intent=intent.model_dump(mode="json"), provider="deterministic",
                     notice="Every selected job will be checked again. The batch creates local drafts for review.",
                     plan=[step.model_dump(mode="json") for step in plan], budget=data.budget.model_dump())
    db.add(task)
    db.commit()
    return detail(db, task)


@router.post("/tasks/{task_id}/queue-selected")
def queue_selected(task_id: int, data: BatchRequest, db=Depends(vault_session)):
    begin_vault_write(db)
    task = find_task(db, task_id)
    if task.status not in {"completed", "partial"} or not task.intent.get("daily"):
        raise HTTPException(409, "Complete the daily search before queueing jobs.")
    eligible = {job["id"] for job in task.result.get("jobs", []) if job.get("eligibility") == "met"}
    chosen = list(dict.fromkeys(data.job_ids))
    if not set(chosen) <= eligible:
        raise HTTPException(422, "Select only confirmed eligible jobs from the daily search.")
    profile = repo.get_profile(db)
    for job_id in chosen:
        job = db.get(core.Job, job_id)
        if not job:
            raise HTTPException(409, "A selected job is no longer available for preparation.")
        check_eligible(db, job, profile)
        enqueue_job(db, job)
    db.commit()
    return {"job_ids": chosen}


@router.post("/tasks/{task_id}/execute", status_code=202)
def execute(task_id: int, data: ExecuteInput, request: Request, background: BackgroundTasks):
    runner = request.app.state.agent
    runner.queue(task_id, retry=False)
    background.add_task(runner.run, task_id)
    return {"id": task_id, "status": "queued"}


@router.post("/tasks/{task_id}/retry", status_code=202)
def retry(task_id: int, data: ExecuteInput, request: Request, background: BackgroundTasks):
    runner = request.app.state.agent
    runner.queue(task_id, retry=True)
    background.add_task(runner.run, task_id)
    return {"id": task_id, "status": "queued"}


@router.post("/tasks/{task_id}/cancel")
def cancel(task_id: int, request: Request):
    request.app.state.agent.cancel(task_id)
    return {"id": task_id}


@router.post("/tasks/{task_id}/pause")
def pause(task_id: int, request: Request):
    request.app.state.agent.cancel(task_id, pause=True)
    return {"id": task_id}


@router.get("/tasks/{task_id}/packages/{package_id}")
def read_package(task_id: int, package_id: int, db=Depends(vault_session)):
    task = find_task(db, task_id)
    if package_id not in task.result.get("packages", {}).values():
        raise HTTPException(404, "Verified draft package not found.")
    package = db.get(AgentPackage, package_id)
    if not package:
        raise HTTPException(404, "The draft or its job has been removed.")
    job, version = db.get(core.Job, package.job_id), db.get(ResumeVersion, package.resume_id)
    if (not job or not version or version.revision != package.resume_revision
            or review_context(db, job, repo.get_profile(db)) != package.context_hash):
        raise HTTPException(409, "This package has changed since verification. Review the current draft in Resume Studio.")
    try:
        verify_claims(db, version)
    except ToolError as error:
        raise HTTPException(409, str(error)) from None
    return {"id": package.id, "job_id": job.id, "resume_id": version.id, "job": job.title, "company": job.company,
            "location": job.location, "application_url": job.application_url,
            "missing_requirements": quality(version.content, version.context, version.one_page)["missing"],
            "resume": {section: [line["text"] for line in lines] for section, lines in version.content.items()},
            "cover_letter": package.cover_letter, "email": package.email, "subject": package.subject,
            "claims_checked": package.claims_checked}
