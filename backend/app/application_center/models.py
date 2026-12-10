from datetime import date, datetime

from sqlalchemy import JSON, Date, DateTime, ForeignKey, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from ..models import Timestamped, utc_now


class CandidateLinks(Base):
    __tablename__ = "candidate_application_links"

    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True)
    portfolio: Mapped[str | None] = mapped_column(String(2048))
    github: Mapped[str | None] = mapped_column(String(2048))
    linkedin: Mapped[str | None] = mapped_column(String(2048))


class ApplicationQueueItem(Timestamped, Base):
    __tablename__ = "application_queue"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    stage: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    resume_id: Mapped[int | None] = mapped_column(ForeignKey("resume_versions.id", ondelete="SET NULL"))
    review: Mapped[dict] = mapped_column(JSON, default=dict)
    submission: Mapped[dict | None] = mapped_column(JSON)
    attachment: Mapped[bytes | None] = mapped_column(LargeBinary)
    error: Mapped[str | None] = mapped_column(String(500))


class ApplicationPackage(Timestamped, Base):
    __tablename__ = "application_packages"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), unique=True)
    resume_id: Mapped[int | None] = mapped_column(ForeignKey("resume_versions.id", ondelete="SET NULL"))
    resume_revision: Mapped[int]
    revision: Mapped[int]
    review: Mapped[dict] = mapped_column(JSON)


class CoverLetterVersion(Base):
    __tablename__ = "cover_letter_versions"
    __table_args__ = (UniqueConstraint("package_id", "revision", name="uq_cover_revision"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("application_packages.id", ondelete="CASCADE"))
    revision: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    sources: Mapped[list] = mapped_column(JSON)
    candidate_edited: Mapped[bool]
    method: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class EmailDraft(Base):
    __tablename__ = "application_email_drafts"
    __table_args__ = (UniqueConstraint("package_id", "revision", name="uq_email_draft_revision"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("application_packages.id", ondelete="CASCADE"))
    revision: Mapped[int]
    recipient: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(240))
    text: Mapped[str] = mapped_column(Text)
    style: Mapped[str] = mapped_column(String(16))
    include_cover: Mapped[bool]
    candidate_edited: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ApplicationApproval(Base):
    __tablename__ = "application_approvals"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("application_packages.id", ondelete="CASCADE"), index=True)
    revision: Mapped[int]
    review_token: Mapped[str] = mapped_column(String(64))
    digest: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)
    resume_pdf: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    cover_pdf: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class SubmissionAttempt(Timestamped, Base):
    __tablename__ = "application_submission_attempts"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True)
    approval_id: Mapped[int] = mapped_column(ForeignKey("application_approvals.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(36), unique=True)
    channel: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16), index=True)
    company_key: Mapped[str] = mapped_column(String(400), index=True)
    title_key: Mapped[str] = mapped_column(String(320))
    url_key: Mapped[str | None] = mapped_column(String(2048), index=True)
    recipient: Mapped[str | None] = mapped_column(String(320))
    sender: Mapped[str | None] = mapped_column(String(320))
    provider_message_id: Mapped[str | None] = mapped_column(String(128))
    provider_thread_id: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(String(250))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)


class ApplicationReply(Base):
    __tablename__ = "application_replies"
    __table_args__ = (UniqueConstraint("application_id", "message_id", name="uq_application_reply"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[str] = mapped_column(String(128))
    thread_id: Mapped[str] = mapped_column(String(128))
    sender: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(240))
    detected: Mapped[str] = mapped_column(String(24))
    reviewed: Mapped[str | None] = mapped_column(String(24))
    received_at: Mapped[datetime] = mapped_column(DateTime)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)


class FollowUpEvent(Base):
    __tablename__ = "application_followup_events"
    __table_args__ = (UniqueConstraint("reminder_key", name="uq_followup_reminder"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    due_on: Mapped[date | None] = mapped_column(Date)
    subject: Mapped[str | None] = mapped_column(String(240))
    text: Mapped[str | None] = mapped_column(Text)
    reminder_key: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class FollowUpSettings(Base):
    __tablename__ = "application_followup_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool]


class GmailGrant(Base):
    __tablename__ = "gmail_grants"

    permission: Mapped[str] = mapped_column(String(12), primary_key=True)
    account: Mapped[str] = mapped_column(String(320))
    sealed_tokens: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
