from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from ..models import Timestamped, utc_now


class ResumeVersion(Timestamped, Base):
    __tablename__ = "resume_versions"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'approved', 'rejected')", name="ck_resume_status"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    candidate_id: Mapped[int | None] = mapped_column(ForeignKey("profiles.id", ondelete="SET NULL"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), index=True)
    title: Mapped[str] = mapped_column(String(240))
    template: Mapped[str] = mapped_column(String(20))
    one_page: Mapped[bool]
    method: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(12), default="draft")
    context: Mapped[dict] = mapped_column(JSON)
    content: Mapped[dict] = mapped_column(JSON)
    explanation: Mapped[list] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(default=1)


class ResumeEvidenceApproval(Base):
    __tablename__ = "resume_evidence_approvals"

    evidence_id: Mapped[int] = mapped_column(ForeignKey("vault_evidence.id", ondelete="CASCADE"), primary_key=True)
    approved_at: Mapped[datetime] = mapped_column(default=utc_now)


class ApplicationResume(Base):
    __tablename__ = "application_resumes"

    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("resume_versions.id", ondelete="CASCADE"), index=True)
