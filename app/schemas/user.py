"""User and settings Pydantic schemas."""

from datetime import datetime
import uuid
from typing import Any, Literal

from pydantic import Field, model_validator

from app.core.preferences import MissingAISetting
from app.schemas.common import AppBaseModel, IDSchema, TimestampSchema

AIProvider = Literal["openai", "anthropic", "groq", "mistral", "openrouter", "ollama", "custom"]
Language = Literal["fr", "en"]
RecommendationDetail = Literal["concise", "detailed"]


class UserProfileUpdate(AppBaseModel):
    """Schema for updating user profile info. What identifies the account (email, sign-in) is out of reach here."""

    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    professional_title: str | None = Field(default=None, max_length=200)



class UserProfileUpdateResponse(AppBaseModel):
    """The profile after an update."""

    first_name: str | None = Field(default=None, max_length=100)
    last_name: str | None = Field(default=None, max_length=100)
    professional_title: str | None = Field(default=None, max_length=200)
    full_name: str | None = Field(default=None, max_length=200)
    created_at: datetime | None = Field(default=None)
    updated_at: datetime | None = Field(default=None)

    @model_validator(mode="after")
    @classmethod
    def set_full_name(cls, data: Any) -> Any:
        if data.first_name and data.last_name:
            data.full_name = f"{data.first_name} {data.last_name}"
        return data


class UserPreferencesUpdate(AppBaseModel):
    """Schema for updating analysis preferences."""

    preferred_language: Language | None = None
    ats_threshold: int | None = Field(default=None, ge=0, le=100)
    recommendation_detail: RecommendationDetail | None = None


class AIProviderUpdate(AppBaseModel):
    """Schema for updating the active AI provider and API key."""

    ai_provider: AIProvider
    ai_model: str | None = Field(
        default=None, max_length=100, description="Can be chosen later: nothing runs without it."
    )
    ai_api_key: str | None = Field(
        default=None,
        description="Plain-text API key — stored encrypted at rest. Can be given later: only "
                    "Ollama and a custom service run without it.",
    )
    ai_base_url: str | None = Field(
        default=None,
        description="Address of the Ollama server (e.g. http://localhost:11434), or of the "
                    "OpenAI-compatible API of a custom service. Ignored by the others.",
    )

    keep_ai_key: bool = Field(
        default=False,
        description="Use the key already saved, for the same service at the same address. "
                    "Ignored when ai_api_key is given. For saving only: a test without a body uses the saved key.",
    )

    @model_validator(mode="after")
    def validate_credentials(self) -> "AIProviderUpdate":
        self.ai_model = self.ai_model or None
        if self.ai_provider == "custom" and not (self.ai_base_url or "").strip():
            raise ValueError("ai_base_url is required for a custom service")
        return self


AIProviderTestError = MissingAISetting | Literal[
    "key_rejected",
    "model_not_found",
    "rate_limited",
    "timeout",
    "unreachable",
    "endpoint_refused",
    "failed",
]


class AIProviderTestResponse(AppBaseModel):
    """Response after testing an AI provider connection."""

    success: bool
    provider: str | None
    model: str | None
    message: str
    latency_ms: int | None = None
    error_code: AIProviderTestError | None = Field(
        default=None, description="What went wrong, for the client to word. None on success."
    )


class AIProviderModelsResponse(AppBaseModel):
    """Models a provider currently exposes to the caller's credentials."""

    provider: AIProvider
    models: list[str] = Field(
        default_factory=list,
        description="Model identifiers usable as `ai_model`, sorted alphabetically.",
    )


class UserResponse(IDSchema, TimestampSchema):
    """Full user profile response."""

    email: str
    first_name: str | None = None
    last_name: str | None = None
    full_name: str | None = None
    professional_title: str | None = None
    avatar_url: str | None = None
    auth_provider: str
    ai_provider: AIProvider | None = Field(default=None, description="None until one is chosen.")
    ai_model: str | None = None
    has_ai_key: bool = Field(default=False, description="A key is saved. The key itself never comes back.")
    ai_configured: bool = Field(default=False, description="The service chosen has all it needs to run.")
    ai_base_url: str | None = None
    preferred_language: Language
    ats_threshold: int
    recommendation_detail: RecommendationDetail
    is_active: bool
    email_verified: bool
    confirm_email_by: datetime | None = Field(
        default=None,
        description="After that, only the account routes answer. None once the address is confirmed.",
    )
    created_at: datetime
    updated_at: datetime


    @model_validator(mode="before")
    @classmethod
    def extract_settings_fields(cls, data: Any) -> Any:
        """Extract settings fields from the related preferences object."""

        if not isinstance(data, dict):
            # It's an ORM object with a preferences relationship
            preferences = getattr(data, "preferences", None)
            if preferences:
                # Create a dict with all required fields
                result = {
                    "id": str(data.id),
                    "email": data.email,
                    "first_name": data.first_name,
                    "last_name": data.last_name,
                    "full_name": f"{data.first_name} {data.last_name}" if data.first_name and data.last_name else None,
                    "professional_title": data.professional_title,
                    "avatar_url": data.avatar_url,
                    "auth_provider": data.auth_provider,
                    "email_verified": data.email_verified,
                    "confirm_email_by": data.confirm_email_by,
                    "is_active": getattr(data, "is_active", True),
                    "created_at": getattr(data, "created_at", None),
                    "updated_at": getattr(data, "updated_at", None),
                    # Flattened preference fields
                    "ai_provider": preferences.ai_provider,
                    "ai_model": preferences.ai_model,
                    "has_ai_key": bool(preferences.ai_api_key_encrypted),
                    "ai_configured": preferences.ai_configured,
                    "ai_base_url": preferences.ai_base_url,
                    "preferred_language": preferences.preferred_language,
                    "ats_threshold": preferences.ats_threshold,
                    "recommendation_detail": preferences.recommendation_detail,
                 
                }
                return result
            return data

        # It's already a dict, copy preferences fields if available
        if "preferences" in data and data["preferences"]:
            preferences = data["preferences"]
            if isinstance(preferences, dict):
                data["ai_provider"] = preferences.get("ai_provider")
                data["ai_model"] = preferences.get("ai_model")
                data["has_ai_key"] = bool(preferences.get("ai_api_key_encrypted"))
                data["ai_configured"] = bool(preferences.get("ai_configured"))
                data["ai_base_url"] = preferences.get("ai_base_url")
                data["preferred_language"] = preferences.get("preferred_language")
                data["ats_threshold"] = preferences.get("ats_threshold")
                data["recommendation_detail"] = preferences.get("recommendation_detail")
            


        return data
    




