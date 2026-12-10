
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from ..discovery.schemas import Level
from ..resume.schemas import ProviderName
from ..schemas import Input


Goal = Annotated[str, StringConstraints(min_length=3, max_length=500)]
Term = Annotated[str, StringConstraints(min_length=1, max_length=100)]
JobID = Annotated[int, Field(gt=0)]
Workflow = Literal["discover", "prepare", "batch", "gaps", "followups", "interview", "summary", "projects", "evidence"]
JobSelection = Annotated[list[JobID], Field(max_length=100)]


class Budget(Input):
    max_steps: int = Field(default=16, ge=1, le=20)
    timeout_seconds: int = Field(default=180, ge=5, le=300)
    max_sources: int = Field(default=20, ge=1, le=20)
    max_jobs: int = Field(default=500, ge=10, le=500)
    retries: int = Field(default=1, ge=0, le=2)


class PlanRequest(Input):
    goal: Goal
    provider: ProviderName = "deterministic"
    authorize_external: bool = False
    budget: Budget = Field(default_factory=Budget)


class Intent(Input):
    workflow: Workflow
    roles: list[Term] = Field(default_factory=list, max_length=60)
    locations: list[Term] = Field(default_factory=list, max_length=60)
    remote: bool = False
    level: Level | None = None
    count: int = Field(default=5, ge=1, le=100)
    job_id: JobID | None = None
    query: Term | None = None
    prohibited_actions: list[Literal["send_email", "submit_application", "publish", "upload", "execute"]] = Field(default_factory=list)
    verification_only: bool = False
    job_ids: JobSelection = Field(default_factory=list)
    daily: bool = False
    work_mode: Literal["any", "remote", "hybrid", "onsite"] = "any"
    job_type: Literal["any", "internship", "full_time"] = "any"


class Step(Input):
    id: int
    tool: str
    args: dict
    needs: list[int] = Field(default_factory=list)


class ExecuteInput(Input):
    approved: Literal[True]


class BatchRequest(Input):
    job_ids: JobSelection = Field(min_length=1, max_length=100)
    budget: Budget = Field(default_factory=lambda: Budget(timeout_seconds=300))


class SearchArgs(Input):
    roles: list[Term] = Field(default_factory=list, max_length=60)
    locations: list[Term] = Field(default_factory=list, max_length=60)
    remote: bool = False
    level: Level | None = None
    job_id: JobID | None = None
    new_application: bool = False
    projects_only: bool = False
    job_ids: JobSelection = Field(default_factory=list)
    daily: bool = False
    work_mode: Literal["any", "remote", "hybrid", "onsite"] = "any"
    job_type: Literal["any", "internship", "full_time"] = "any"


class CountArgs(Input):
    count: int = Field(ge=1, le=100)
    verification_only: bool = False
    daily: bool = False


class EvidenceArgs(Input):
    query: Term | None = None


class JobResult(Input):
    id: JobID
    title: str
    company: str
    location: str
    score: float | None = None
    assessed_weight: int | None = None
    eligibility: Literal["met", "uncertain", "not_met"] | None = None
    reasons: list[str] = Field(default_factory=list)
    filter_gaps: list[str] = Field(default_factory=list)
    published_at: str | None = None
    discovered_on: str | None = None
    application_url: str | None = None
    source: str = ""
    platform_names: list[str] = Field(default_factory=list)
    origin: Literal["public_board", "reviewed_import"] | None = None
    experience: str = ""
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    preference_rank: int = 0


class JobsOutput(Input):
    jobs: list[JobResult]
    near: list[JobResult] = Field(default_factory=list)
    exclusions: dict[str, int] = Field(default_factory=dict)
    scanned: int | None = None
    capped: bool = False


class RequirementsOutput(JobsOutput):
    requirements: dict[int, dict[str, list[str]]]


class ProfileOutput(Input):
    present: bool
    skills: int
    projects: int


class DiscoveryOutput(Input):
    sources: list[dict]
    errors: list[str]
    imported: int
    enabled: int = 0
    seen: int = 0
    limited: bool = False


class EvidenceRef(Input):
    id: int
    document_id: int
    source: str
    page: int | None = None
    line_start: int | None = None
    score: float


class EvidenceOutput(Input):
    by_job: dict[int, list[EvidenceRef]] = Field(default_factory=dict)
    matches: list[EvidenceRef] = Field(default_factory=list)
    issue: str | None = None


class DraftOutput(Input):
    # Scalar references and counts only. Content belongs to Resume Studio and agent packages.
    drafts: dict[int, int] = Field(default_factory=dict)
    packages: dict[int, int] = Field(default_factory=dict)
    issues: dict[int, str] = Field(default_factory=dict)
    claims_checked: int = 0


class SkillGap(Input):
    skill: str
    requested: int
    status: Literal["existing", "missing", "uncertain"]


class GapsOutput(Input):
    skills: list[SkillGap]
    learning: list[str]


class InterviewOutput(Input):
    job_id: JobID
    questions: list[str]


class HistoryOutput(Input):
    rows: list[dict]
    total: int


class AnalyticsOutput(Input):
    total: int
    counts: dict[str, int]
    response_rate: float | None
    interview_rate: float | None
    rejection_rate: float | None
    average_response_days: float | None
    timed_responses: int
    by_role: list[dict]
    by_company: list[dict]
    by_source: list[dict]
    over_time: list[dict]
