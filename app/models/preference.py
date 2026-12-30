"""
Preference ORM model.

This model stores user preferences for the AI provider and analysis.
"""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, false
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.preferences import (
    MissingAISetting,
    PreferencesDefaultConfigs,
    missing_ai_setting,
)
from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.user import User


class Preference(BaseModel):
    """User preferences."""

    __tablename__ = "preferences"
    
 
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
    )
    # -------------------------------------------------------------------------
    # AI provider preferences (stored encrypted)
    # -------------------------------------------------------------------------
    ai_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    ai_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    ai_api_key_encrypted: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="User's AI provider API key — AES-256 encrypted at rest",
    )
    ai_base_url: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="User's AI provider base URL",
    )
    ai_configured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(),
        comment="The AI service chosen has all it needs: a model, and a key when it takes one",
    )
    welcome_seen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(),
        comment="The welcome window of the dashboard was completed or skipped",
    )
    # -------------------------------------------------------------------------
    # Analysis preferences
    # -------------------------------------------------------------------------
    preferred_language: Mapped[str] = mapped_column(
        String(10), nullable=False, default=PreferencesDefaultConfigs.preferred_language
    )
    ats_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=PreferencesDefaultConfigs.ats_threshold,
        comment="Minimum ATS score the user considers acceptable (0-100)"
    )
    recommendation_detail: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PreferencesDefaultConfigs.recommendation_detail,
        comment="Level of detail for AI recommendations: concise | detailed"
    )


    # -------------------------------------------------------------------------
    # Relationships
    # -------------------------------------------------------------------------
    user: Mapped["User"] = relationship("User", back_populates="preferences")

    @property
    def missing_ai_setting(self) -> MissingAISetting | None:
        return missing_ai_setting(self.ai_provider, self.ai_model, bool(self.ai_api_key_encrypted))

    def __repr__(self) -> str:
        return f"<Preference id={self.id} user_id={self.user_id}>"