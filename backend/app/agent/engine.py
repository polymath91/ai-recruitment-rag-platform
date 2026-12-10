
from threading import Event, Lock
from time import monotonic

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models import utc_now
from ..vault.service import begin_vault_write
from .models import AgentEvent, AgentTask
from .planning import plan_for
from .schemas import Budget, Intent, Step
from .tools import Context, ToolError, validate_step


ACTIVE = {"queued", "running"}
RETRYABLE = {"failed", "partial", "cancelled", "interrupted", "paused"}


class Stopped(Exception):
    pass


def permissions_for(intent):
    permissions = {"inspect_local"}
    if intent.workflow in {"discover", "prepare", "projects"}:
        permissions.add("refresh_enabled_public_boards")
    if intent.workflow in {"prepare", "batch"}:
        permissions.add("create_local_drafts")
    return permissions


def validate_plan(plan, intent, budget):
    expected = plan_for(intent)
    if not plan or len(plan) > budget.max_steps:
        raise ToolError("The plan exceeds the configured step budget.")
    for step in plan:
        validate_step(step, permissions_for(intent))
    if plan != expected:
        raise ToolError("The plan does not match the supported dependency graph for this intent.")


def events_for(db, task_id):
    return list(db.scalars(select(AgentEvent).where(AgentEvent.task_id == task_id).order_by(AgentEvent.id)))


def has_warning(output):
    return any(output.get(key) for key in ("errors", "issues", "issue", "limited", "capped"))


def no_input(step, outputs):
    if step.tool == "search_evidence" and step.args.get("query"):
        return None
    source = {
        "analyze_requirements": ("search_jobs", ("jobs", "near")),
        "check_eligibility": ("analyze_requirements", ("jobs", "near")),
        "rank_jobs": ("check_eligibility", ("jobs", "near")),
        "search_evidence": ("rank_jobs", ("jobs",)),
        "draft_resumes": ("rank_jobs", ("jobs",)),
        "draft_cover_letters": ("draft_resumes", ("drafts",)),
        "prepare_packages": ("draft_cover_letters", ("packages",)),
    }.get(step.tool)
    if source and not any(outputs.get(source[0], {}).get(key) for key in source[1]):
        return "No matching jobs supplied to this step." if source[0] not in {"draft_resumes", "draft_cover_letters"} else (
            "No drafts supplied to this step.")
    return None


class AgentRunner:
    def __init__(self, engine, embedder, discovery):
        self.engine, self.embedder, self.discovery = engine, embedder, discovery
        self.lock = Lock()
        self.control = Lock()
        self.active = {}
        self.paused = set()
        self.progress = {}

    def recover(self):
        with Session(self.engine) as db:
            db.execute(update(AgentTask).where(AgentTask.status.in_(ACTIVE)).values(status="interrupted"))
            db.execute(update(AgentEvent).where(AgentEvent.status == "running").values(
                status="interrupted", error="The backend stopped before this step completed.",
            ))
            db.commit()

    def queue(self, task_id, *, retry):
        if not self.lock.acquire(blocking=False):
            raise HTTPException(409, "An agent task is already running.")
        try:
            with Session(self.engine) as db:
                begin_vault_write(db)
                task = db.get(AgentTask, task_id)
                if not task:
                    raise HTTPException(404, "Agent task not found.")
                try:
                    intent, budget = Intent.model_validate(task.intent), Budget.model_validate(task.budget)
                    validate_plan([Step.model_validate(step) for step in task.plan], intent, budget)
                except (ToolError, ValidationError):
                    raise HTTPException(409, "This stored plan is invalid. Review a new plan.") from None
                if retry:
                    if task.status not in RETRYABLE or task.approved_at is None:
                        raise HTTPException(409, "Only a previously authorized task with unresolved work can resume.")
                    if task.retries_used >= budget.retries or task.elapsed_ms >= budget.timeout_seconds * 1000:
                        raise HTTPException(409, "This task has exhausted its execution budget. Review a new plan.")
                    latest = {event.step_id: event for event in events_for(db, task.id)}
                    if all(latest.get(step["id"]) and latest[step["id"]].verified for step in task.plan):
                        raise HTTPException(409, "All steps finished. Review a new plan to refresh partial results.")
                    task.retries_used += 1
                elif task.status != "planned":
                    raise HTTPException(409, "Only a planned task can be authorized.")
                else:
                    task.approved_at = utc_now()
                task.status, task.cancel_requested = "queued", False
                db.commit()
            with self.control:
                self.active[task_id] = Event()
        except BaseException:
            self.lock.release()
            raise

    def cancel(self, task_id, *, pause=False):
        # Signal the worker before taking the write lock so a running draft transaction can stop.
        with self.control:
            flag = self.active.get(task_id)
            if flag is not None:
                if pause:
                    self.paused.add(task_id)
                else:
                    self.paused.discard(task_id)
                flag.set()
        with Session(self.engine) as db:
            begin_vault_write(db)
            task = db.get(AgentTask, task_id)
            if not task:
                raise HTTPException(404, "Agent task not found.")
            if task.status in ACTIVE:
                task.cancel_requested = True
            elif task.status == "planned" and not pause:
                task.status = "cancelled"
            elif task.status != ("paused" if pause else "cancelled"):
                raise HTTPException(409, "This task has already stopped.")
            db.commit()

    def run(self, task_id):
        try:
            self.execute(task_id)
        except Exception:
            # A local database or execution failure should leave a recoverable task.
            with Session(self.engine) as db:
                task = db.get(AgentTask, task_id)
                if task and task.status in ACTIVE:
                    task.status = "interrupted"
                    db.execute(update(AgentEvent).where(
                        AgentEvent.task_id == task_id, AgentEvent.status == "running",
                    ).values(status="interrupted", error="The local execution stopped before committing this step."))
                    db.commit()
        finally:
            with self.control:
                self.active.pop(task_id, None)
                self.paused.discard(task_id)
            self.lock.release()

    def execute(self, task_id):
        with Session(self.engine) as db:
            task = db.get(AgentTask, task_id)
            intent, budget = Intent.model_validate(task.intent), Budget.model_validate(task.budget)
            plan = [Step.model_validate(step) for step in task.plan]
            validate_plan(plan, intent, budget)
            if task.approved_at is None:
                raise ToolError("The plan needs authorization.")
            saved = {event.step_id: event.output for event in events_for(db, task_id) if event.verified}
            initial_ms = task.elapsed_ms
            task.status = "running"
            db.commit()

        start = monotonic()
        deadline = start + budget.timeout_seconds - initial_ms / 1000
        flag = self.active[task_id]
        outputs = {}
        verified = set()
        status = None
        for step in plan:
            if flag.is_set() or monotonic() >= deadline:
                status = "cancelled" if flag.is_set() else "partial" if outputs else "failed"
                break
            if step.id in saved and all(parent in verified for parent in step.needs):
                outputs[step.tool] = saved[step.id]
                verified.add(step.id)
                continue
            if any(parent not in verified for parent in step.needs):
                with Session(self.engine) as db:
                    db.add(AgentEvent(task_id=task_id, step_id=step.id, tool=step.tool, status="skipped",
                                      error="A required step did not complete."))
                    db.commit()
                continue
            tool, args = validate_step(step, permissions_for(intent))
            for _ in range(1 + (budget.retries if tool.retryable else 0)):
                outcome = self.invoke(task_id, step, tool, args, outputs, budget, deadline, flag)
                if outcome is not None:
                    outputs[step.tool] = outcome
                    verified.add(step.id)
                    break
                if flag.is_set() or monotonic() >= deadline:
                    break

        with Session(self.engine) as db:
            task = db.get(AgentTask, task_id)
            task.elapsed_ms = initial_ms + round((monotonic() - start) * 1000)
            if flag.is_set():
                status = "paused" if task_id in self.paused else "cancelled"
            if status is None:
                status = ("failed" if not outputs else "partial") if len(verified) != len(plan) else (
                    "partial" if any(has_warning(output) for output in outputs.values()) else "completed"
                )
            selected = outputs.get("rank_jobs", {}).get("jobs", [])
            ranked = outputs.get("rank_jobs", {})
            discovery = outputs.get("discover_jobs", {})
            search = outputs.get("search_jobs", {})
            checked = outputs.get("check_eligibility", {})
            evaluated = checked.get("jobs", []) + checked.get("near", [])
            package = outputs.get("prepare_packages", {})
            if status in {"completed", "partial"} and "rank_jobs" in outputs:
                if not selected and not (intent.verification_only and ranked.get("near")):
                    status = "no_matches"
                elif intent.workflow in {"prepare", "batch"} and not package.get("packages"):
                    status = "partial"
            task.result = {
                "jobs": selected, "packages": package.get("packages", {}),
                "near": [job for job in ranked.get("near", []) if job.get("filter_gaps") or intent.verification_only],
                "needs_verification": [job for job in checked.get("jobs", []) if job["eligibility"] == "uncertain"],
                "rejected": [job for job in evaluated if job["eligibility"] == "not_met"],
                "sources": discovery.get("sources", []), "discovery_errors": discovery.get("errors", []),
                "source_count": discovery.get("enabled", 0), "discovered": discovery.get("seen", 0),
                "imported": discovery.get("imported", 0), "scanned": search.get("scanned") or 0,
                "relevant": len(search.get("jobs", [])),
                "evaluated": len(evaluated), "eligible": sum(job["eligibility"] == "met" for job in checked.get("jobs", [])),
                "exclusions": search.get("exclusions", {}), "resumes": len(outputs.get("draft_resumes", {}).get("drafts", {})),
                "claims_checked": package.get("claims_checked", 0),
                "issues": package.get("issues", {}),
                "budget_exhausted": monotonic() >= deadline,
            }
            task.status = status
            db.commit()

    def invoke(self, task_id, step, tool, args, outputs, budget, deadline, flag):
        with Session(self.engine) as db:
            event = AgentEvent(task_id=task_id, step_id=step.id, tool=step.tool)
            db.add(event)
            db.commit()
            event_id = event.id
        start = monotonic()
        limit = min(deadline, start + tool.timeout)

        def checkpoint():
            if flag.is_set():
                raise Stopped
            if monotonic() >= limit:
                raise TimeoutError

        with Session(self.engine) as db:
            try:
                if tool.effect == "local_draft":
                    begin_vault_write(db)
                checkpoint()
                def progress(done, total, company, found):
                    self.progress[task_id] = {"done": done, "total": total, "company": company, "found": found}
                ctx = Context(db, task_id, outputs, budget, self.embedder, self.discovery, checkpoint, progress)
                output = tool.output.model_validate(tool.run(ctx, args)).model_dump(mode="json")
                checkpoint()
                self.progress.pop(task_id, None)
                event = db.get(AgentEvent, event_id)
                empty = no_input(step, outputs)
                if step.tool == "discover_jobs" and not output.get("enabled"):
                    empty = "No job boards enabled. Add recommended boards or import a listing."
                event.status = "no_op" if empty else "partial" if has_warning(output) else "completed"
                event.error, event.verified, event.output = empty, True, output
                event.duration_ms = round((monotonic() - start) * 1000)
                db.get(AgentTask, task_id).elapsed_ms += event.duration_ms
                db.commit()
                return output
            except Exception as error:
                self.progress.pop(task_id, None)
                db.rollback()
                event = db.get(AgentEvent, event_id)
                event.duration_ms = round((monotonic() - start) * 1000)
                db.get(AgentTask, task_id).elapsed_ms += event.duration_ms
                event.status = "cancelled" if isinstance(error, Stopped) else "failed"
                if isinstance(error, Stopped):
                    event.error = "Cancelled at an execution checkpoint."
                elif isinstance(error, TimeoutError):
                    event.error = "The execution deadline was reached."
                elif isinstance(error, ToolError):
                    event.error = str(error)
                elif isinstance(error, ValidationError):
                    event.error = "Tool input or output failed schema validation."
                else:
                    event.error = "The local tool did not complete. Review the plan and retry."
                db.commit()
                return None
