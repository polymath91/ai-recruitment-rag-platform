from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from ..schemas import Input


Template = Literal["classic", "modern", "compact"]
ProviderName = Literal["deterministic", "ollama", "openai_compatible"]
Section = Literal["contact", "summary", "skills", "experience", "projects", "education", "certifications", "achievements"]
SECTIONS = ("contact", "summary", "skills", "experience", "projects", "education", "certifications", "achievements")
HEADINGS = {
    "summary": "Professional Summary", "skills": "Technical Skills", "experience": "Work Experience",
    "projects": "Relevant Projects", "education": "Education", "certifications": "Certifications", "achievements": "Achievements",
}
LineText = Annotated[str, StringConstraints(min_length=1, max_length=2000, strip_whitespace=True, pattern=r"^[^\x00-\x08\x0a-\x1f]+$")]
EvidenceIDs = Annotated[list[Annotated[int, Field(ge=1)]], Field(max_length=100)]


class TargetInput(Input):
    job_id: int | None = Field(default=None, ge=1)
    role: str = Field(default="", max_length=160)
    company: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=20000)

    @model_validator(mode="after")
    def check_target(self):
        if not self.job_id and not (self.role and self.company and self.description):
            raise ValueError("Choose a saved job or enter a role, company, and description.")
        return self


class GenerationOptions(Input):
    provider: ProviderName = "deterministic"
    authorize_external: bool = False
    evidence_ids: EvidenceIDs = Field(default_factory=list)


class GenerateInput(GenerationOptions):
    target: TargetInput
    template: Template = "classic"
    one_page: bool = False


class RegenerateInput(GenerationOptions):
    sections: list[Section] = Field(min_length=1, max_length=8)


class EditInput(Input):
    title: Annotated[str, StringConstraints(min_length=1, max_length=240)]
    template: Template
    one_page: bool = False
    sections: dict[Section, Annotated[list[LineText], Field(max_length=50)]]
    revision: int = Field(ge=1)


class ReviewInput(Input):
    decision: Literal["approved", "rejected"]
    revision: int = Field(ge=1)


class ApproveEvidenceInput(Input):
    evidence_ids: EvidenceIDs


class AssociateInput(Input):
    version_id: int = Field(ge=1)
    mark_ready: bool = False


class Citation(BaseModel):
    evidence_id: str
    document_id: int | None = None
    document_hash: str
    source: str
    excerpt: str
    page: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    approved: bool


class Claim(BaseModel):
    text: str
    citations: list[Citation] = Field(default_factory=list)


class ProviderPlan(Input):
    # A model can rank known item IDs. It cannot write exported factual text.
    order: list[str] = Field(max_length=240)


class ProviderCheck(Input):
    provider: Literal["ollama", "openai_compatible"]
    authorize_external: bool = False


class LocalModelInput(Input):
    model: Annotated[str, StringConstraints(min_length=1, max_length=160)]
