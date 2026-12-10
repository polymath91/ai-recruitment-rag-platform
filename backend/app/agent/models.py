
from datetime import datetime

from sqlalchemy import ForeignKey, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from ..models import Timestamped, utc_now


class AgentTask(Timestamped, Base):
    __tablename__ = "agent_tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    goal: Mapped[str] = mapped_column(String(500))
    intent: Mapped[dict] = mapped_column(JSON)
    provider: Mapped[str] = mapped_column(String(30))
    notice: Mapped[str | None]
    plan: Mapped[list] = mapped_column(JSON)
    budget: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="planned", index=True)
    approved_at: Mapped[datetime | None]
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    retries_used: Mapped[int] = mapped_column(default=0)
    elapsed_ms: Mapped[int] = mapped_column(default=0)
    result: Mapped[dict] = mapped_column(JSON, default=dict)


class AgentEvent(Base):
    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("agent_tasks.id", ondelete="CASCADE"), index=True)
    step_id: Mapped[int]
    tool: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(16), default="running")
    output: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None]
    duration_ms: Mapped[int] = mapped_column(default=0)
    verified: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class AgentPackage(Base):
    __tablename__ = "agent_packages"
    __table_args__ = (UniqueConstraint("task_id", "job_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("agent_tasks.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    resume_id: Mapped[int] = mapped_column(ForeignKey("resume_versions.id", ondelete="CASCADE"))
    resume_revision: Mapped[int]
    context_hash: Mapped[str] = mapped_column(String(64))
    cover_letter: Mapped[str]
    email: Mapped[str]
    subject: Mapped[str]
    claims_checked: Mapped[int]
