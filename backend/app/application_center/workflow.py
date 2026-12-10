import asyncio
import logging
import re
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, parseaddr
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .. import models as core, repository as repo
from ..schemas import Status
from ..vault.service import begin_vault_write
from .gmail import DeliveryError, GmailError, GOOGLE_ID
from .models import ApplicationApproval, ApplicationReply, FollowUpEvent, FollowUpSettings, GmailGrant, SubmissionAttempt
from .packages import get_drafts, get_package, job_and_application, verified_approval


RESERVATION_AGE = timedelta(minutes=2)
CLOSED = {Status.REJECTED, Status.WITHDRAWN, Status.ARCHIVED, Status.OFFER}
logger = logging.getLogger(__name__)


def email_message(approval, key, sender=None):
    snapshot = approval.snapshot
    message = EmailMessage(policy=SMTP)
    if sender or snapshot.get("sender"):
        message["From"] = sender or snapshot["sender"]
    message["To"] = snapshot["recipient"]
    message["Subject"] = snapshot["subject"]
    message["Message-ID"] = f"<{key}@hirepilot.local>"
    message["Date"] = format_datetime(core.utc_now().replace(tzinfo=timezone.utc))
    message.set_content(snapshot["email"])
    message.add_attachment(approval.resume_pdf, maintype="application", subtype="pdf", filename=snapshot["resume_name"])
    if approval.cover_pdf:
        message.add_attachment(approval.cover_pdf, maintype="application", subtype="pdf", filename=snapshot["cover_name"])
    return message.as_bytes()


def attempt_info(attempt, approval=None):
    if approval is None:
        # Only the attempt metadata is serialized by default.
        recipient = attempt.recipient
    else:
        recipient = approval.snapshot.get("recipient")
    return {
        "id": attempt.id, "channel": attempt.channel, "state": display_state(attempt), "recipient": recipient,
        "provider_message_id": attempt.provider_message_id, "provider_thread_id": attempt.provider_thread_id,
        "error": attempt.error, "created_at": attempt.created_at, "updated_at": attempt.updated_at,
        "submitted_at": attempt.submitted_at,
    }


def display_state(attempt):
    return "uncertain" if attempt.state == "pending" and attempt.created_at < core.utc_now() - RESERVATION_AGE else attempt.state


def mark_applied(application, *, reapply=False):
    if not application.applied_on:
        application.applied_on = date.today()
    if application.status != Status.APPLIED and (
        reapply or application.status in {Status.DISCOVERED, Status.SAVED, Status.PREPARING, Status.READY}
    ):
        old_status = application.status
        application.status = Status.APPLIED
        application.activities.append(core.Activity(kind="status_changed", previous_status=old_status, new_status=Status.APPLIED))


def previous_attempts(db, job, application, recipient):
    conditions = [SubmissionAttempt.application_id == application.id]
    if job.url_key:
        conditions.append(SubmissionAttempt.url_key == job.url_key)
    same_role = (SubmissionAttempt.company_key == repo.normalized(job.company)) & (
        SubmissionAttempt.title_key == repo.normalized(job.title)
    )
    conditions.append(same_role & (SubmissionAttempt.recipient == recipient if recipient else SubmissionAttempt.recipient.is_(None)))
    return list(db.scalars(select(SubmissionAttempt).where(or_(*conditions))))


def legacy_submitted(db, job):
    if not job.url_key:
        return False
    return db.scalar(select(core.Application.id).join(core.Job).where(
        core.Job.url_key == job.url_key, core.Job.id != job.id, core.Application.applied_on.is_not(None),
    )) is not None


def submit(db, gmail, job_id, data, *, write_started=False, on_confirmed=None):
    if not data.confirmed:
        raise HTTPException(422, "Confirm this exact application before submitting.")
    if not write_started:
        begin_vault_write(db)
    job, application = job_and_application(db, job_id)
    key = str(data.key)
    replay = db.scalar(select(SubmissionAttempt).where(SubmissionAttempt.key == key))
    if replay:
        saved = db.get(ApplicationApproval, replay.approval_id)
        if replay.application_id != application.id or replay.approval_id != data.approval_id or (
            replay.channel != data.channel or saved.digest != data.digest
        ):
            raise HTTPException(409, "That idempotency key belongs to a different confirmed action.")
        return attempt_info(replay)
    approval = verified_approval(db, job, application, data.approval_id, data.digest)
    snapshot = approval.snapshot
    if (snapshot["method"] == "portal") != (data.channel == "portal"):
        raise HTTPException(409, "This submission method differs from the approved method.")
    recipient = snapshot["recipient"] if snapshot["method"] == "email" else None
    if data.channel == "gmail":
        # Verify identity before reserving a send. This check performs no network action.
        if not snapshot.get("sender"):
            raise HTTPException(409, "Connect Gmail and approve the package again with the verified sender.")
        grant = db.get(GmailGrant, "send")
        if grant is None or grant.account.casefold() != snapshot["sender"].casefold():
            raise HTTPException(409, "The authorized Gmail sender differs from the review. Reapprove before sending.")
    attempts = previous_attempts(db, job, application, recipient)
    if any(attempt.state in {"pending", "uncertain"} for attempt in attempts):
        raise HTTPException(409, "Resolve the previous pending or uncertain submission before trying again.")
    completed = [item for item in attempts if item.state in {"sent", "confirmed"}]
    if any(item.approval_id == approval.id for item in completed):
        raise HTTPException(409, "This approval already produced a submission. Review a new approval for a reapplication.")
    if (completed or application.applied_on or legacy_submitted(db, job)) and not snapshot["reapply"]:
        raise HTTPException(409, "A previous application exists. Explicitly review and approve a reapplication first.")

    gmail_bytes = email_message(approval, key) if data.channel == "gmail" else None
    sender = snapshot["sender"] if data.channel != "portal" else None
    attempt = SubmissionAttempt(
        application_id=application.id, approval_id=approval.id, key=key, channel=data.channel,
        state="pending" if data.channel == "gmail" else "confirmed", company_key=repo.normalized(job.company),
        title_key=repo.normalized(job.title), url_key=job.url_key, recipient=recipient, sender=sender,
    )
    db.add(attempt)
    if gmail_bytes is None:
        attempt.submitted_at = core.utc_now()
        mark_applied(application, reapply=snapshot["reapply"])
        if on_confirmed:
            on_confirmed(attempt)
        db.commit()
        return attempt_info(attempt)
    db.flush()
    attempt_id = attempt.id
    db.commit()
    state, error, message_id, thread_id = "sent", None, None, None
    try:
        token, account = gmail.access("send")
        if account.casefold() != sender.casefold():
            raise GmailError("The connected Gmail account changed after review.")
        job, application = job_and_application(db, job_id)
        verified_approval(db, job, application, data.approval_id, data.digest)
        db.rollback()
        message_id, thread_id = gmail.send(token, gmail_bytes)
    except DeliveryError as failure:
        state, error = ("uncertain" if failure.uncertain else "failed"), str(failure)
    except GmailError as failure:
        state, error = "failed", str(failure)
    except HTTPException:
        db.rollback()
        state, error = "failed", "The approved application changed before Gmail was called."
    begin_vault_write(db)
    attempt = db.get(SubmissionAttempt, attempt_id)
    if attempt is None:
        raise HTTPException(409, "The application was removed during submission. Check Gmail before sending again.")
    if attempt.state == "pending":
        attempt.state, attempt.error = state, error
        attempt.provider_message_id, attempt.provider_thread_id = message_id, thread_id
        if state == "sent":
            attempt.submitted_at = core.utc_now()
            mark_applied(db.get(core.Application, attempt.application_id), reapply=snapshot["reapply"])
        db.commit()
    return attempt_info(attempt)


def reconcile(db, job_id, attempt_id, data):
    if not data.confirmed:
        raise HTTPException(422, "Confirm the outcome you verified before reconciling.")
    begin_vault_write(db)
    _, application = job_and_application(db, job_id)
    attempt = db.get(SubmissionAttempt, attempt_id)
    if attempt is None or attempt.application_id != application.id:
        raise HTTPException(404, "Submission attempt not found.")
    if display_state(attempt) != "uncertain":
        raise HTTPException(409, "Only uncertain submissions can be reconciled.")
    attempt.state = "confirmed" if data.outcome == "sent" else "failed"
    if data.outcome == "sent":
        attempt.error = "Delivery confirmed by the user."
        attempt.submitted_at = attempt.created_at
        approval = db.get(ApplicationApproval, attempt.approval_id)
        mark_applied(application, reapply=approval.snapshot["reapply"])
    else:
        attempt.error = "User confirmed the message was not sent."
    db.commit()
    return attempt_info(attempt)


def classify_reply(subject, snippet):
    text = (subject + " " + snippet)[:1500].casefold()
    rules = {
        "rejection": r"not (?:selected|moving forward)|not be moving|unable to move forward|other candidates|unsuccessful",
        "interview": r"interview (?:invitation|with|availability)|(?:schedule|invite you to|book).{0,35}(?:interview|phone screen)",
        "information_request": r"(?:please|could you).{0,40}(?:provide|send|share|confirm).{0,30}(?:information|details|resume|availability|portfolio)",
        "acknowledgment": r"(?:received|reviewing) your application|thank you for applying|application (?:received|acknowledg)",
    }
    matches = [name for name, pattern in rules.items() if re.search(pattern, text)]
    if "rejection" in matches and "interview" in matches:
        return "uncertain"
    return matches[0] if matches else "uncertain"


def parse_reply(message, thread_id, attempt):
    if not isinstance(message, dict) or message.get("threadId") != thread_id:
        return None
    labels = message.get("labelIds") or []
    message_id = message.get("id")
    if not isinstance(message_id, str) or not GOOGLE_ID.fullmatch(message_id) or (
        message_id == attempt["provider_message_id"] or "SENT" in labels or "DRAFT" in labels
    ):
        return None
    payload = message.get("payload")
    headers = payload.get("headers", []) if isinstance(payload, dict) else []
    by_name = {str(header.get("name", "")).lower(): str(header.get("value", ""))
               for header in headers if isinstance(header, dict)}
    sender = parseaddr(by_name.get("from", ""))[1]
    if not sender or sender.casefold() != attempt["recipient"].casefold():
        return None
    try:
        received = datetime.fromtimestamp(int(message["internalDate"]) / 1000, tz=timezone.utc).replace(tzinfo=None)
    except (ValueError, TypeError, OverflowError, OSError, KeyError):
        return None
    if received < attempt["submitted_at"] - timedelta(minutes=1):
        return None
    subject = " ".join(by_name.get("subject", "").split())[:240]
    return {"message_id": message_id, "thread_id": thread_id, "sender": sender, "subject": subject,
            "received_at": received, "detected": classify_reply(subject, str(message.get("snippet", "")))}


def sync_replies(db, gmail, job_id):
    _, application = job_and_application(db, job_id)
    scope_id = application.id
    rows = [
        {key: getattr(attempt, key) for key in ("provider_message_id", "provider_thread_id", "recipient", "sender", "submitted_at")}
        for attempt in db.scalars(select(SubmissionAttempt).where(
            SubmissionAttempt.application_id == scope_id, SubmissionAttempt.state.in_(("sent", "confirmed")),
            SubmissionAttempt.provider_thread_id.is_not(None), SubmissionAttempt.recipient.is_not(None),
            SubmissionAttempt.sender.is_not(None), SubmissionAttempt.submitted_at.is_not(None),
        ))
    ]
    if not rows:
        return {"found": 0, "threads": 0, "errors": [], "message": "Only sent applications with saved Gmail threads can be checked."}
    db.rollback()
    try:
        token, account = gmail.access("read")
    except GmailError as error:
        raise HTTPException(409, str(error)) from error
    targets = {item["provider_thread_id"]: item for item in rows if item["sender"].casefold() == account.casefold()}
    if not targets:
        raise HTTPException(409, "Connect reply reading for the Gmail account that sent these applications.")
    candidates, errors = {}, []
    for thread_id, attempt in targets.items():
        try:
            for message in gmail.thread(token, thread_id):
                parsed = parse_reply(message, thread_id, attempt)
                if parsed:
                    candidates[parsed["message_id"]] = parsed
        except GmailError as error:
            errors.append(str(error))
    begin_vault_write(db)
    if db.get(core.Application, scope_id) is None:
        raise HTTPException(404, "Application not found.")
    existing = set(db.scalars(select(ApplicationReply.message_id).where(ApplicationReply.application_id == scope_id)))
    for key in candidates.keys() - existing:
        db.add(ApplicationReply(application_id=scope_id, **candidates[key]))
    count = len(candidates.keys() - existing)
    db.commit()
    return {"found": count, "threads": len(targets), "errors": errors}


def review_reply(db, application, reply, data):
    reply.reviewed, reply.reviewed_at = data.classification, core.utc_now()
    if data.update_tracker:
        mapped = {
            "interview": Status.INTERVIEW, "acknowledgment": Status.RESPONSE,
            "rejection": Status.REJECTED, "information_request": Status.RESPONSE,
        }
        status = mapped.get(data.classification)
        if status in {Status.RESPONSE, Status.INTERVIEW} and application.status in CLOSED:
            raise HTTPException(409, "The application has progressed beyond this reply status. Review the label without changing the tracker.")
        if status == Status.RESPONSE and application.status == Status.INTERVIEW:
            raise HTTPException(409, "The tracker already records an interview. Review the label without changing it.")
        if status and status != application.status:
            old_status = application.status
            application.status = status
            application.activities.append(core.Activity(kind="status_changed", previous_status=old_status, new_status=status))
    db.commit()


def followup(db, job, application, data):
    if data.action in {"schedule", "draft"} and application.status in CLOSED and not data.include_closed:
        raise HTTPException(409, "Include this closed application explicitly before creating a follow up.")
    subject = text = None
    date_value = data.due_on if data.action == "schedule" else application.follow_up_on
    if data.action == "schedule":
        if not data.due_on:
            raise HTTPException(422, "Choose a follow up date.")
        application.follow_up_on = data.due_on
    elif data.action == "complete":
        application.follow_up_on = None
    else:
        if not application.applied_on:
            raise HTTPException(409, "Record the original submission before drafting a follow up.")
        profile = repo.get_profile(db)
        name = profile.name if profile else ""
        subject = "Follow up on " + " ".join(job.title.split())[:200]
        text = (f"Hello,\n\nI am following up on my application for the {job.title} role at {job.company}. "
                "I would be glad to provide any additional information.\n\nThank you for your time,\n" + name)
    event = FollowUpEvent(application_id=application.id, kind=data.action, due_on=date_value, subject=subject, text=text)
    db.add(event)
    db.commit()
    return followup_info(event)


def followup_info(event):
    return {key: getattr(event, key) for key in ("id", "kind", "due_on", "subject", "text", "created_at")}


def followup_state(application, today):
    if not application.follow_up_on or not application.applied_on or application.status in CLOSED:
        return None
    if application.follow_up_on < today:
        return "overdue"
    return "due_today" if application.follow_up_on == today else "upcoming"


def record_reminders(engine):
    with Session(engine) as db:
        settings = db.get(FollowUpSettings, 1)
        if not settings or not settings.enabled:
            return
        db.rollback()
        begin_vault_write(db)
        today = date.today()
        apps = list(db.scalars(select(core.Application).where(
            core.Application.follow_up_on <= today, core.Application.applied_on.is_not(None),
            core.Application.status.not_in(CLOSED),
        )))
        keys = {f"{item.id}:{item.follow_up_on}" for item in apps}
        existing = set(db.scalars(select(FollowUpEvent.reminder_key).where(FollowUpEvent.reminder_key.in_(keys)))) if keys else set()
        for item in apps:
            key = f"{item.id}:{item.follow_up_on}"
            if key not in existing:
                db.add(FollowUpEvent(application_id=item.id, kind="reminder", due_on=item.follow_up_on, reminder_key=key))
        db.commit()


async def reminder_loop(engine, stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(record_reminders, engine)
        except SQLAlchemyError:
            logger.warning("Could not write local application follow up reminders.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=45)
        except TimeoutError:
            continue
