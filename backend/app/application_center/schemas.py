import re
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import EmailStr, Field, HttpUrl, StringConstraints, field_validator

from ..schemas import Input

Style = Literal["short", "standard"]
Permission = Literal["send", "read"]
Method = Literal["email", "portal"]
ReplyType = Literal["interview", "acknowledgment", "rejection", "information_request", "uncertain"]


class ScreeningInput(Input):
    question: str = Field(min_length=3, max_length=500)


class LinksInput(Input):
    portfolio: HttpUrl | None = None
    github: HttpUrl | None = None
    linkedin: HttpUrl | None = None

    @field_validator("portfolio", "github", "linkedin")
    @classmethod
    def safe_links(cls, value):
        if value and (value.scheme != "https" or value.username or value.password):
            raise ValueError("Supply an HTTPS link without credentials.")
        return value


class GenerateInput(Input):
    style: Style = "standard"
    provider: Literal["deterministic", "ollama", "openai_compatible"] = "deterministic"
    authorize_external: bool = False


class DraftInput(Input):
    revision: int = Field(ge=1)
    recipient: EmailStr | None = None
    subject: Annotated[str, StringConstraints(min_length=1, max_length=240, pattern=r"^[^\x00-\x1f\x7f]+$")]
    email: str = Field(min_length=1, max_length=12000)
    cover_letter: str = Field(min_length=1, max_length=12000)
    include_cover: bool = False

    @field_validator("email", "cover_letter")
    @classmethod
    def verify_text(cls, text):
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
            raise ValueError("Remove control characters from the draft.")
        return text


class ApprovalInput(Input):
    revision: int = Field(ge=1)
    review_token: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    method: Method
    acknowledge_edits: bool = False
    reapply: bool = False


class SubmissionInput(Input):
    approval_id: int = Field(ge=1)
    digest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    key: UUID
    confirmed: bool
    channel: Literal["gmail", "portal", "manual_email"]


class ReconcileInput(Input):
    outcome: Literal["sent", "not_sent"]
    confirmed: bool


class ReplyReview(Input):
    classification: ReplyType
    update_tracker: bool = False


class FollowUpInput(Input):
    due_on: date | None = None
    action: Literal["schedule", "draft", "complete"]
    include_closed: bool = False


class ReminderInput(Input):
    enabled: bool
