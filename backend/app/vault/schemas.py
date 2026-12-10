from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from ..schemas import Input


DocumentType = Literal["resume", "text", "project", "certificate", "manual"]
UploadType = Literal["resume", "text", "project", "certificate"]
EvidenceType = Literal["skill", "project", "work_experience", "education", "achievement", "technology", "certification"]


class ManualInput(Input):
    title: Annotated[str, StringConstraints(min_length=1, max_length=190)]
    evidence_type: EvidenceType
    text: Annotated[str, StringConstraints(min_length=1, max_length=12000)]


class EvidenceFilters(Input):
    document_id: int | None = Field(default=None, ge=1)
    document_type: DocumentType | None = None
    evidence_type: EvidenceType | None = None


class SearchInput(Input):
    query: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    filters: EvidenceFilters = Field(default_factory=EvidenceFilters)
    top_k: int = Field(default=8, ge=1, le=30)


class DocumentSummary(BaseModel):
    id: int
    name: str
    document_type: DocumentType
    file_format: str
    content_hash: str
    size_bytes: int
    status: Literal["ready", "failed"]
    processing_error: str | None
    ingested_at: AwareDatetime
    processed_at: AwareDatetime


class Source(BaseModel):
    document_id: int
    name: str
    document_type: DocumentType
    page: int | None
    line_start: int
    line_end: int


class EvidenceView(BaseModel):
    id: int
    evidence_type: EvidenceType
    value: str
    excerpt: str
    confidence: float
    source: Source
    review: Literal["unreviewed", "approved", "rejected"] = "unreviewed"


class EvidenceReview(Input):
    decision: Literal["approved", "rejected", "unreviewed"]


class EvidenceCorrection(Input):
    text: Annotated[str, StringConstraints(min_length=1, max_length=12000)]


class DocumentDetail(DocumentSummary):
    extracted_text: str
    chunk_count: int
    evidence: list[EvidenceView]


class SearchHit(BaseModel):
    chunk_id: int
    score: float
    source: Source
    excerpt: str
    evidence_ids: list[int]
