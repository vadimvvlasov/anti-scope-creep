"""Domain records (store shape) and API schemas (request/response shape).

Records mirror the relational tables in docs/spec.md "Data model" (see `app/db.py`).
"""

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    PlainSerializer,
    StringConstraints,
)

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_EMAIL_LENGTH = 254
MAX_TITLE_LENGTH = 250

# C0 control characters except tab and newline; they are not valid in DOCX XML.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f]")


def strip_control_chars(value: str) -> str:
    return _CONTROL_CHARS.sub("", value)

MAX_QUESTION_LENGTH = 500


class RiskLevel(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ContractStatus(StrEnum):
    UPLOADED = "uploaded"
    ANALYZING = "analyzing"
    DONE = "done"
    FAILED = "failed"


class RiskCategory(StrEnum):
    SCOPE_CREEP = "scope_creep"
    UNLIMITED_REVISIONS = "unlimited_revisions"
    ONE_SIDED_TERMINATION = "one_sided_termination"
    IP_TRANSFER_BEFORE_PAYMENT = "ip_transfer_before_payment"
    UNCAPPED_LIABILITY = "uncapped_liability"
    UNFAVORABLE_PAYMENT_TERMS = "unfavorable_payment_terms"


class FileType(StrEnum):
    PDF = "pdf"
    TXT = "txt"


class ContractGoal(StrEnum):
    """The answer to "What are you doing with this contract?" (docs/spec.md "Contract goal")."""

    BEFORE_SIGNING = "before_signing"
    NEGOTIATING = "negotiating"
    ALREADY_SIGNED = "already_signed"
    JUST_CURIOUS = "just_curious"


# ----------------------------------------------------------------------------
# Domain records
# ----------------------------------------------------------------------------


@dataclass
class UserRecord:
    id: UUID
    email: str
    password_hash: str
    created_at: datetime
    role: str = "user"


@dataclass
class ContractRecord:
    id: UUID
    user_id: UUID
    filename: str
    title: str
    file_type: FileType
    file_size: int | None
    source_text: str
    status: ContractStatus
    created_at: datetime
    updated_at: datetime
    analyzed_at: datetime | None = None
    analysis_started_at: datetime | None = None
    analysis_run_id: UUID | None = None
    analysis_resumes: int = 0
    goal: ContractGoal | None = None


@dataclass(frozen=True)
class FindingRecord:
    id: UUID
    contract_id: UUID
    category: RiskCategory
    risk_level: RiskLevel
    quoted_text: str
    explanation: str
    suggested_change: str
    # Code-point offsets of the quote in source_text; both None when it was not located.
    start_char: int | None
    end_char: int | None


@dataclass(frozen=True)
class EmailDraftRecord:
    id: UUID
    contract_id: UUID
    subject: str
    body: str
    created_at: datetime


# ----------------------------------------------------------------------------
# API schemas
# ----------------------------------------------------------------------------


def _format_utc(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


UtcDateTime = Annotated[datetime, PlainSerializer(_format_utc, return_type=str)]
TrimmedTitle = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE_LENGTH),
    BeforeValidator(lambda v: strip_control_chars(v) if isinstance(v, str) else v),
]
TrimmedQuestion = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUESTION_LENGTH)
]


def normalize_email(value: object) -> object:
    """Trim and lower-case an email before validation and lookup."""
    return value.strip().lower() if isinstance(value, str) else value


# EmailStr (email-validator) also enforces the 254-character limit.
RegisterEmail = Annotated[EmailStr, BeforeValidator(normalize_email)]
LoginEmail = Annotated[str, BeforeValidator(normalize_email), Field(min_length=1, max_length=MAX_EMAIL_LENGTH)]


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: RegisterEmail
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: LoginEmail
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class User(BaseModel):
    id: UUID
    email: str
    role: Literal["user"]
    created_at: UtcDateTime


class AuthResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"]
    expires_in: int
    user: User


class RenameContractRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: TrimmedTitle


class ExportReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["pdf", "docx"]


class RiskSummary(BaseModel):
    overall_risk_level: RiskLevel
    high_count: int
    medium_count: int
    low_count: int


class ContractSummary(BaseModel):
    id: UUID
    title: str
    filename: str
    file_type: FileType
    file_size: int | None
    status: ContractStatus
    created_at: UtcDateTime
    updated_at: UtcDateTime
    analyzed_at: UtcDateTime | None
    overall_risk_level: RiskLevel | None
    goal: ContractGoal | None


class Finding(BaseModel):
    id: UUID
    category: RiskCategory
    risk_level: RiskLevel
    quoted_text: str
    explanation: str
    suggested_change: str
    start_char: int | None
    end_char: int | None


class EmailDraft(BaseModel):
    id: UUID
    subject: str
    body: str
    created_at: UtcDateTime


class ContractDetail(ContractSummary):
    source_text: str
    risk_summary: RiskSummary | None
    findings: list[Finding]
    email_draft: EmailDraft | None


class ContractPage(BaseModel):
    items: list[ContractSummary]
    total_count: int
    page: int
    page_size: int
    total_pages: int


class HistoryQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: TrimmedQuestion


class HistoryQueryResult(BaseModel):
    question: str
    answer: str
    sql: str | None
    columns: list[str]
    rows: list[list[str | int | float | None]]
    row_count: int
    truncated: bool


class AnalyticsEventName(StrEnum):
    """The funnel events of docs/analytics.md; anything else is rejected."""

    PAGEVIEW = "pageview"
    IDENTIFY = "identify"
    SIGNUP_COMPLETED = "signup_completed"
    ANALYSIS_STARTED = "analysis_started"
    REPORT_EXPORTED = "report_exported"
    PRO_CTA_CLICKED = "pro_cta_clicked"
    PRO_WAITLIST_JOINED = "pro_waitlist_joined"
    SCAN_PHOTO_CLICKED = "scan_photo_clicked"


EventText = Annotated[str, StringConstraints(max_length=100)]


class EventProperties(BaseModel):
    """The only properties an event may carry (docs/analytics.md). Fixed keys and short
    values, so the table cannot hold contract data or anything else."""

    model_config = ConfigDict(extra="forbid")

    path: EventText | None = None
    utm_source: EventText | None = None
    utm_medium: EventText | None = None
    utm_campaign: EventText | None = None
    utm_content: EventText | None = None
    referrer_host: EventText | None = None
    anon_id: EventText | None = None
    input: Literal["file", "text", "retry"] | None = None
    format: Literal["pdf", "docx"] | None = None
    placement: Literal["header", "daily_limit", "scan_photo"] | None = None
    screen: Literal["mobile", "desktop"] | None = None
    goal: ContractGoal | None = None
    price_usd: int | None = Field(default=None, ge=0, le=10_000)


class AnalyticsEvent(BaseModel):
    """One product event from the frontend."""

    model_config = ConfigDict(extra="forbid")

    event: AnalyticsEventName
    distinct_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")]
    properties: EventProperties = Field(default_factory=EventProperties)


class HealthStatus(BaseModel):
    status: Literal["ok", "unavailable"]


class VersionInfo(BaseModel):
    version: str


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody
