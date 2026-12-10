from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base
from ..models import Timestamped


class JobSource(Timestamped, Base):
    __tablename__ = "job_sources"
    __table_args__ = (UniqueConstraint("provider", "board", name="uq_job_source_board"), {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(16))
    board: Mapped[str] = mapped_column(String(80))
    company: Mapped[str] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(default=True)
    last_success: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(String(300))


class JobDiscovery(Base):
    __tablename__ = "job_discovery"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), index=True)
    details: Mapped[dict] = mapped_column(JSON)
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    unavailable: Mapped[bool] = mapped_column(default=False)
    dismissed: Mapped[bool] = mapped_column(default=False)


class JobObservation(Base):
    __tablename__ = "job_observations"
    __table_args__ = (UniqueConstraint("provider", "board", "external_id", name="uq_provider_posting"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("job_sources.id", ondelete="SET NULL"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(16))
    board: Mapped[str] = mapped_column(String(80))
    external_id: Mapped[str] = mapped_column(String(160))
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    misses: Mapped[int] = mapped_column(default=0)


class DiscoveryRun(Base):
    __tablename__ = "discovery_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    trigger: Mapped[str] = mapped_column(String(20))
    finished_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    result: Mapped[dict] = mapped_column(JSON)


class DiscoverySchedule(Base):
    __tablename__ = "discovery_schedule"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool]
    interval_minutes: Mapped[int]
    next_run: Mapped[datetime | None] = mapped_column(DateTime)
