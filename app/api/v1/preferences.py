"""
Settings router — user profile, AI provider, and preferences.
"""

from app.schemas.preference import ProviderPreferencesResponse
from app.factory.preference_factory import PreferenceFactory
from app.schemas.preference import PreferenceUpdateRequest
from app.schemas.user import UserProfileUpdateResponse
from app.services.preference_services import PreferenceService
from fastapi import APIRouter, Depends, HTTPException, status
import uuid
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.core.endpoint_guard import (
    EndpointRefusedError,
    ensure_endpoint_allowed,
    normalize_custom_endpoint,
)
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.logging import get_logger
from app.core.preferences import missing_ai_setting
from app.models.preference import Preference
from app.repositories.user_repo import UserRepository
from app.schemas.common import MessageResponse
from app.schemas.user import (
    AIProviderTestResponse,
    AIProviderUpdate,
    UserPreferencesUpdate,
    UserProfileUpdate,
    UserResponse,
)
from app.schemas.preference import PreferencesResponseByUser

logger = get_logger(__name__)
router = APIRouter(prefix="/preferences", tags=["Preferences"])

@router.get(
    "/profile",
    response_model=PreferencesResponseByUser,
    summary="Get user profile preferences",
)
async def get_preferences(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> PreferencesResponseByUser:
    service = PreferenceService(db)
    preferences = await service.get_user_preferences(user_id)
    return preferences

@router.patch(
    "/profile",
    response_model=UserProfileUpdateResponse,
    summary="Update user profile (name, title)",
)
async def update_profile(
    body: UserProfileUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> UserProfileUpdateResponse:
    preference_service = PreferenceService(db)
    result = await preference_service.update_user_profile(user_id, body)
    return result


@router.patch(
    "/analysis",
    response_model=PreferencesResponseByUser,
    summary="Update analysis preferences (language, ATS threshold, detail level)",
)
async def update_preferences(
    body: PreferenceUpdateRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> PreferencesResponseByUser:
    preference_service = PreferenceService(db)
    preference = await preference_service.update_analysis_preferences(user_id, body)
    return preference


@router.post(
    "/welcome-seen",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remember that the welcome window was completed or skipped",
)
async def mark_welcome_seen(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await PreferenceService(db).mark_welcome_seen(user_id)


async def _checked_base_url(body: AIProviderUpdate) -> str | None:
    """The address to use with this provider, or None when it takes none."""
    if body.ai_provider not in ("ollama", "custom"):
        return None
    base_url = (body.ai_base_url or "").strip() or None
    if base_url and body.ai_provider == "custom":
        base_url = normalize_custom_endpoint(base_url)
    await ensure_endpoint_allowed(base_url or "")
    return base_url


def _kept_api_key(body: AIProviderUpdate, preferences: Preference) -> str | None:
    """
    The saved key, still encrypted, for settings that ask to keep it.

    It was given for one service at one address: anywhere else it would hand
    the user's key to somebody else.
    """
    same_service = body.ai_provider == preferences.ai_provider
    addresses = {(url or "").rstrip("/") for url in (body.ai_base_url, preferences.ai_base_url)}
    same_address = body.ai_provider not in ("ollama", "custom") or len(addresses) == 1
    if not (same_service and same_address and preferences.ai_api_key_encrypted):
        raise BadRequestError("The saved API key belongs to another service — enter it again.")
    return preferences.ai_api_key_encrypted


@router.put(
    "/ai-provider",
    response_model=ProviderPreferencesResponse,
    summary="Set active AI provider and API key",
)
async def update_ai_provider(
    body: AIProviderUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProviderPreferencesResponse:
    from app.services.provider_service import ProviderService

    body.ai_base_url = await _checked_base_url(body)

    repo = UserRepository(db)
    user = await repo.get_by_id_with_preferences(uuid.UUID(user_id))


    # Encrypt API key before storing
    if body.ai_api_key:
        body.ai_api_key = ProviderService.encrypt_api_key(body.ai_api_key)
    elif body.keep_ai_key:
        body.ai_api_key = _kept_api_key(body, user.preferences)
    else:
        body.ai_api_key = None

    preference_service = PreferenceService(db)
    await preference_service.update_ai_provider(user_id, body)
    await db.commit()

    logger.info(
        "AI provider updated",
        extra={"user_id": user_id, "provider": body.ai_provider, "model": body.ai_model},
    )
    await db.refresh(user)
    return ProviderPreferencesResponse.model_validate(user)


@router.post(
    "/ai-provider/test",
    response_model=AIProviderTestResponse,
    summary="Test the connection to an AI provider",
    description=(
        "With a body, tests those settings and saves nothing. "
        "Without one, tests the settings already saved."
    ),
)
async def test_ai_provider(
    body: AIProviderUpdate | None = None,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> AIProviderTestResponse:
    from app.services.provider_service import ProviderService

    if body is not None:
        missing = missing_ai_setting(body.ai_provider, body.ai_model, bool(body.ai_api_key))
        if missing:
            return ProviderService.incomplete(missing, body.ai_provider, body.ai_model)
        try:
            base_url = await _checked_base_url(body)
        except EndpointRefusedError as exc:
            return AIProviderTestResponse(
                success=False,
                provider=body.ai_provider,
                model=body.ai_model,
                message=str(exc),
                error_code="endpoint_refused",
            )
        return await ProviderService.test_connection(
            body.ai_provider, body.ai_model, body.ai_api_key or "", base_url or ""
        )

    repo = UserRepository(db)
    user = await repo.get_by_id_with_preferences(uuid.UUID(user_id))
    if user.preferences is None:
        raise NotFoundError("AI preferences")

    return await ProviderService.test_provider(user.preferences)


