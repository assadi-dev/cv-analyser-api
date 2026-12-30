"""Analyse Pydantic schemas."""

import uuid
from typing import Any, Literal

from pydantic import Field

from app.schemas.common import AppBaseModel, IDSchema, TimestampSchema

# ---------------------------------------------------------------------------
# SSE event schemas (streaming)
# ---------------------------------------------------------------------------

SSEEventType = Literal["progress", "result", "error", "done"]
AnalyseStep = Literal["parsing", "ats", "scoring", "recommendations"]


class SSEProgressEvent(AppBaseModel):
    """Emitted during each agent node execution."""

    type: Literal["progress"] = "progress"
    step: AnalyseStep
    progress: int = Field(ge=0, le=100, description="Overall progress percentage")
    data: dict[str, Any] = Field(default_factory=dict)


class SSEResultEvent(AppBaseModel):
    """Emitted when the full analysis is complete."""

    type: Literal["result"] = "result"
    score_global: int
    score_ats: int
    score_competences: int
    score_experience: int
    keywords_found: list[str]
    keywords_missing: list[str]
    recommandations: list[dict[str, Any]]


class SSEErrorEvent(AppBaseModel):
    """Emitted if the agent encounters a fatal error."""

    type: Literal["error"] = "error"
    message: str
    error_code: str


class SSEDoneEvent(AppBaseModel):
    """Emitted as the final event to close the SSE stream."""

    type: Literal["done"] = "done"
    analyse_id: uuid.UUID


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class AnalyseRequest(AppBaseModel):
    """What an analysis attached to a candidature is started with."""

    candidature_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Candidature to attach this analysis to — the link is recorded on "
            "the candidature (candidatures.analyse_id) and replaces any "
            "previous one. Omit for a standalone analysis."
        ),
    )
    cv_id: uuid.UUID | None = Field(
        default=None,
        description="The stored CV the text came from",
    )
    analyse_id: uuid.UUID | None = Field(
        default=None, description="Id the client chose for the analysis"
    )
    job_description: str = Field(
        ...,
        description="Raw job offer text",
    )
    cv_text: str | None = Field(
        default=None,
        description="Text of the CV to analyse",
    )

class AnalyseRequestTemporary(AppBaseModel):
    """Request body to start an AI analysis (no auth required)."""
    cv_text: str = Field(
        ...,
        description="CV text to analyse",
    )
    job_description: str = Field(
        ...,
        description="Raw job offer text",
    )
    analyse_id: uuid.UUID | None = Field(
        default=None, description="Id the client chose for the analysis"
    )


# Chat schemas live in app/schemas/chat.py — conversations are persisted in
# their own tables; analyses only keep a pointer to them (conversation_id).


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------

class RecommandationItem(AppBaseModel):
    """A single AI recommendation."""

    type: Literal["warning", "success", "info"]
    title: str
    description: str
    impact: Literal["high", "medium", "low"] = "medium"


class AnalyseStopResponse(AppBaseModel):
    """Outcome of a request to stop an analysis."""

    cancelled: bool
    message: str | None = None


class AnalyseResponse(IDSchema, TimestampSchema):
    """Full analysis result."""

    user_id: uuid.UUID
    cv_id: uuid.UUID | None
    status: str
    job_description: str
    score_global: int
    score_ats: int
    score_competences: int
    score_experience: int
    keywords_found: list[str]
    keywords_missing: list[str]
    recommandations: list[dict[str, Any]]
    conversation_id: uuid.UUID | None = None
    ai_provider: str
    ai_model: str
