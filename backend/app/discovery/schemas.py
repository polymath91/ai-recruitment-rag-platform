from datetime import date, datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from ..schemas import Input, JobInput


Provider = Literal["greenhouse", "lever", "ashby", "smartrecruiters"]
Level = Literal["internship", "entry", "mid", "senior"]


class SourceInput(Input):
    provider: Provider
    board: str = Field(min_length=1, max_length=512)
    company: str = Field(min_length=1, max_length=200)
    enabled: bool = True


class SourceUpdate(Input):
    enabled: bool


class ScheduleInput(Input):
    enabled: bool = False
    interval_minutes: int = Field(default=60, ge=15, le=1440)


class JobAction(Input):
    action: Literal["save", "dismiss", "restore", "archive", "prepare"]


class ImportedJob(JobInput):
    discovered_on: date = Field(default_factory=date.today)
    external_id: str | None = Field(default=None, min_length=1, max_length=160)
    department: str = Field(default="", max_length=240)
    employment_type: str = Field(default="", max_length=120)
    level: Level | None = None
    salary: str = Field(default="", max_length=320)
    published_at: datetime | None = None
    source_updated_at: datetime | None = None
    graduation_min: int | None = Field(default=None, ge=1900, le=2100)
    graduation_max: int | None = Field(default=None, ge=1900, le=2100)

    @field_validator("published_at", "source_updated_at")
    @classmethod
    def timezone_required(cls, value):
        if value is not None and value.utcoffset() is None:
            raise ValueError("Published and updated timestamps must include a timezone.")
        return value

    @model_validator(mode="after")
    def graduation_range(self):
        if self.graduation_min and self.graduation_max and self.graduation_min > self.graduation_max:
            raise ValueError("Graduation range is reversed.")
        return self


class BulkInput(Input):
    format: Literal["csv", "json"]
    content: str = Field(min_length=1, max_length=1_000_000)
