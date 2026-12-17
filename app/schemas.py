"""Pydantic v2 models for the API, the LLM contract and the stored lead."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Urgency(StrEnum):
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"


class InboundLead(BaseModel):
    """Raw inquiry as received by the webhook. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sender_name: str = Field(min_length=1, max_length=200)
    sender_email: EmailStr
    subject: str = Field(default="", max_length=500)
    # Kept well under the Google Sheets limit of 50,000 characters per cell.
    raw_message: str = Field(min_length=1, max_length=20_000)
    source: str = Field(min_length=1, max_length=100)

    @property
    def email_key(self) -> str:
        """Case-insensitive identity used for duplicate detection."""
        return str(self.sender_email).lower()


class LLMExtraction(BaseModel):
    """The strict JSON schema the model must fill.

    Sentences are arrays so the schema itself fixes how many there are.
    """

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(description="Sender's full name; fall back to the given sender name.")
    company_name: str | None = Field(description="Company name, or null if not stated.")
    estimated_budget: float | None = Field(
        description="Stated budget as a plain number in the sender's currency, no conversion. "
        "Lower bound of a range. Null if no budget is stated."
    )
    service_needed: str = Field(description="Short label for the service requested.")
    urgency: Urgency
    intent_score: int = Field(ge=0, le=100, description="Buying intent from 0 to 100.")
    summary_sentences: list[str] = Field(
        min_length=2, max_length=2, description="Exactly two sentences summarising the inquiry."
    )
    reply_sentences: list[str] = Field(
        min_length=3, max_length=3, description="Exactly three polite sentences replying."
    )


class LeadExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: NonEmpty
    company_name: str | None
    estimated_budget: float | None = Field(ge=0, allow_inf_nan=False)
    service_needed: NonEmpty
    urgency: Urgency
    intent_score: int = Field(ge=0, le=100)
    summary: NonEmpty
    drafted_reply: NonEmpty


class LeadRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_id: str
    received_at: datetime
    inbound: InboundLead
    extraction: LeadExtraction


class LeadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["created", "duplicate"]
    sender_email: str
    lead_id: str | None = None
    lead: LeadExtraction | None = None
    notification: Literal["slack", "console", "failed", "skipped"] = "skipped"


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    model: str
    slack_enabled: bool
    auth_enabled: bool
