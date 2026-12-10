from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, StringConstraints, model_validator


ShortText = Annotated[str, StringConstraints(max_length=160)]
Name = Annotated[str, StringConstraints(min_length=1, max_length=160, strip_whitespace=True)]
Tag = Annotated[str, StringConstraints(min_length=1, max_length=120, strip_whitespace=True)]
Tags = Annotated[list[Tag], Field(max_length=60)]
Notes = Annotated[str, StringConstraints(max_length=12000)]
Degree = Literal["high_school", "associate", "bachelor", "master", "doctorate", "other"]
WorkMode = Literal["unspecified", "remote", "hybrid", "onsite"]


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class EducationInput(Input):
    institution: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    field: ShortText = ""
    degree: Degree
    graduation_year: Annotated[int, Field(ge=1900, le=2100)] | None = None


class ExperienceInput(Input):
    title: Name
    organization: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    kind: Literal["employment", "internship"]
    start_date: date
    end_date: date | None = None
    description: Notes = ""

    @model_validator(mode="after")
    def validate_dates(self):
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("Experience end date must be on or after the start date.")
        return self


class ProjectInput(Input):
    name: Name
    description: Notes = ""
    skills: Tags = Field(default_factory=list)


class ProfileInput(Input):
    name: Name
    email: EmailStr | None = None
    phone: Annotated[str, StringConstraints(max_length=60)] = ""
    summary: Notes = ""
    skills: Tags = Field(default_factory=list)
    education: list[EducationInput] = Field(default_factory=list, max_length=50)
    experience: list[ExperienceInput] = Field(default_factory=list, max_length=50)
    projects: list[ProjectInput] = Field(default_factory=list, max_length=50)
    target_roles: Tags = Field(default_factory=list)
    preferred_locations: Tags = Field(default_factory=list)
    remote_preference: Literal["any", "remote", "hybrid", "onsite"] = "any"
    experience_level: Literal["unspecified", "student", "entry", "mid", "senior"] = "unspecified"
    job_type: Literal["any", "internship", "full_time"] = "any"
    freshness_days: Literal[0, 7, 14, 30] = 0


class JobInput(Input):
    title: Name
    company: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    description: Annotated[str, StringConstraints(min_length=1, max_length=40000)]
    required_skills: Tags = Field(default_factory=list)
    preferred_skills: Tags = Field(default_factory=list)
    experience_requirements: Notes = ""
    education_requirements: Notes = ""
    minimum_years: Annotated[Decimal, Field(ge=0, le=80, decimal_places=1)] | None = None
    minimum_degree: Degree | None = None
    location: ShortText = ""
    work_mode: WorkMode = "unspecified"
    source: Annotated[str, StringConstraints(max_length=120)] = ""
    application_url: HttpUrl | None = None
    discovered_on: date

    @model_validator(mode="after")
    def validate_requirements(self):
        if self.minimum_degree == "other":
            raise ValueError("Use the education notes for requirements outside the degree list.")
        if self.application_url and (self.application_url.username or self.application_url.password):
            raise ValueError("Application URLs cannot contain credentials.")
        return self


class Status(StrEnum):
    DISCOVERED = "discovered"
    SAVED = "saved"
    PREPARING = "preparing"
    READY = "ready_to_apply"
    APPLIED = "applied"
    RESPONSE = "response_received"
    INTERVIEW = "interview"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    ARCHIVED = "archived"


SUBMITTED_STATUSES = {Status.APPLIED, Status.RESPONSE, Status.INTERVIEW, Status.OFFER}


class ApplicationInput(Input):
    status: Status
    notes: Notes = ""
    applied_on: date | None = None
    follow_up_on: date | None = None
