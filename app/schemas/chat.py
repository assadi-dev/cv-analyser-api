"""
Pydantic schemas for the persistent chat conversations.

The analysis context (CV, job offer, score, recommendations) is sent once, with
the first question, and snapshotted on the conversation. Resuming only requires
`conversation_id` + `question`.
"""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from app.schemas.common import AppBaseModel, IDSchema, TimestampSchema

# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class ChatStopResponse(AppBaseModel):
    """Outcome of a request to stop an answer."""

    cancelled: bool
    message: str | None = None


class ChatStreamRequest(AppBaseModel):
    """
    Body of the streaming chat endpoint.

    Three modes:
      - from an analysis:  analyse_id + question. The server reads the CV, the
        job offer, the score and the recommendations from that analysis;
      - standalone:        cv_text + job_description (+ optional score /
        recommandations), for a thread with no analysis behind it;
      - resume:            conversation_id + question only. Any context sent
        alongside is ignored — the stored context wins.
    """

    conversation_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Resume an existing conversation. When set, the analysis context "
            "in this body is ignored: the stored snapshot is authoritative."
        ),
    )
    analyse_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Analysis to attach this conversation to. The link is recorded on "
            "the analysis itself (analyses.conversation_id); the analysis must "
            "belong to the caller."
        ),
    )

    question: str = Field(..., min_length=1, max_length=4000, description="Question from user")
    message_id: uuid.UUID | None = Field(
        default=None,
        description="Id to give the answer, chosen by the client to stop it",
    )

    # --- Analysis context, first message only --------------------------------
    cv_text: str | None = Field(default=None, description="CV text the assistant reasons on")
    job_description: str | None = Field(default=None, description="Raw job offer text")
    score_global: int | None = Field(
        default=None, ge=0, le=100, description="Match score (0-100)"
    )
    recommandations: list[dict[str, Any]] | None = Field(
        default=None, description="Recommendations produced by the analysis"
    )

    @model_validator(mode="after")
    def _require_context_on_first_message(self) -> "ChatStreamRequest":
        if self.conversation_id is not None or self.analyse_id is not None:
            # Resuming, or attaching to an analysis the server will read the
            # context from — nothing more is needed from the client.
            return self

        if not (self.cv_text and self.job_description):
            raise ValueError(
                "cv_text and job_description are required when starting a new "
                "conversation without analyse_id"
            )
        return self


class ChatConversationUpdate(AppBaseModel):
    """PATCH body — rename and/or archive a conversation."""

    title: str | None = Field(default=None, min_length=1, max_length=255)
    is_archived: bool | None = None


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------


class ChatMessageResponse(IDSchema):
    """One message in a conversation."""

    conversation_id: uuid.UUID
    seq: int
    role: Literal["user", "assistant"]
    content: str
    # The model's thinking, for an answer from a model that exposes it.
    reasoning: str | None = None
    # Tokens generated for this message; reasoning_tokens is the part of it spent
    # thinking. Both 0 for a user message.
    output_tokens: int = 0
    reasoning_tokens: int = 0
    is_partial: bool
    # The user stopped the answer: set on what was received of it, or on the
    # question when nothing was.
    is_cancelled: bool = False
    created_at: datetime


class ChatConversationSummary(IDSchema, TimestampSchema):
    """
    Listing payload.

    Deliberately excludes cv_text / job_description: both are multi-KB and
    would bloat every response.
    """

    title: str
    last_message_at: datetime
    message_count: int
    is_archived: bool
    score_global: int | None = None
    ai_provider: str
    ai_model: str


class ChatConversationDetail(ChatConversationSummary):
    """Full conversation, including the context snapshot."""

    cv_text: str | None = None
    job_description: str | None = None
    recommandations: list[dict[str, Any]] = Field(default_factory=list)
    language: str


class ChatContextUsage(AppBaseModel):
    """
    How full the model's context window is — what the chat's context button shows.

    `used_tokens` is an estimate of the prompt the next question would get, not
    a count from the provider.
    """

    conversation_id: uuid.UUID | None = Field(
        default=None,
        description="None before the first message: no conversation exists yet.",
    )
    provider: str
    model: str
    context_window: int | None = Field(
        default=None,
        description=(
            "The model's context window in tokens. None when the provider does "
            "not publish it (OpenAI) or could not be asked."
        ),
    )
    used_tokens: int = Field(ge=0)
    usage_percent: float | None = Field(
        default=None,
        description="used_tokens as a share of context_window; None when the window is unknown.",
    )
