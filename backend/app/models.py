from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Timestamped:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class Profile(Timestamped, Base):
    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(60))
    summary: Mapped[str] = mapped_column(Text)
    remote_preference: Mapped[str] = mapped_column(String(20))
    experience_level: Mapped[str] = mapped_column(String(24))
    skills: Mapped[list["Skill"]] = relationship(cascade="all, delete-orphan", order_by="Skill.id")
    education: Mapped[list["Education"]] = relationship(cascade="all, delete-orphan", order_by="Education.id")
    experience: Mapped[list["Experience"]] = relationship(cascade="all, delete-orphan", order_by="Experience.id")
    projects: Mapped[list["Project"]] = relationship(cascade="all, delete-orphan", order_by="Project.id")
    preferences: Mapped[list["Preference"]] = relationship(cascade="all, delete-orphan", order_by="Preference.id")


class ProfileItem:
    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), index=True)


class Skill(ProfileItem, Base):
    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(String(120))


class Education(ProfileItem, Base):
    __tablename__ = "education"

    institution: Mapped[str] = mapped_column(String(200))
    field: Mapped[str] = mapped_column(String(160))
    degree: Mapped[str] = mapped_column(String(30))
    graduation_year: Mapped[int | None]


class Experience(ProfileItem, Base):
    __tablename__ = "experience"

    title: Mapped[str] = mapped_column(String(160))
    organization: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    description: Mapped[str] = mapped_column(Text)


class Project(ProfileItem, Base):
    __tablename__ = "projects"

    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text)
    skills: Mapped[list["ProjectSkill"]] = relationship(cascade="all, delete-orphan", order_by="ProjectSkill.id")


class ProjectSkill(Base):
    __tablename__ = "project_skills"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))


class Preference(ProfileItem, Base):
    __tablename__ = "profile_preferences"

    kind: Mapped[str] = mapped_column(String(20))
    value: Mapped[str] = mapped_column(String(120))


class Job(Timestamped, Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("company_key", "title_key", name="uq_job_company_title"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    company: Mapped[str] = mapped_column(String(200))
    title_key: Mapped[str] = mapped_column(String(320))
    company_key: Mapped[str] = mapped_column(String(400))
    description: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(String(160))
    work_mode: Mapped[str] = mapped_column(String(20))
    source: Mapped[str] = mapped_column(String(120))
    application_url: Mapped[str | None] = mapped_column(Text)
    url_key: Mapped[str | None] = mapped_column(String(2048), unique=True)
    discovered_on: Mapped[date] = mapped_column(Date, index=True)
    requirements: Mapped[list["JobRequirement"]] = relationship(cascade="all, delete-orphan", order_by="JobRequirement.id")
    application: Mapped["Application"] = relationship(cascade="all, delete-orphan", single_parent=True)


class JobRequirement(Base):
    __tablename__ = "job_requirements"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    value: Mapped[str] = mapped_column(Text)
    minimum_years: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    mandatory: Mapped[bool]


class Application(Timestamped, Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), unique=True)
    status: Mapped[str] = mapped_column(String(24), index=True)
    notes: Mapped[str] = mapped_column(Text)
    applied_on: Mapped[date | None] = mapped_column(Date)
    follow_up_on: Mapped[date | None] = mapped_column(Date)
    activities: Mapped[list["Activity"]] = relationship(cascade="all, delete-orphan")


class Activity(Base):
    __tablename__ = "application_activity"

    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    previous_status: Mapped[str | None] = mapped_column(String(24))
    new_status: Mapped[str | None] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, index=True)
