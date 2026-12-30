"""
Models router — lists the models each AI provider makes available.
"""

import uuid

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.core.logging import get_logger
from app.repositories.preference_repo import PreferenceRepository
from app.schemas.user import AIProvider, AIProviderModelsResponse
from app.services.model_catalog_service import ModelCatalogService

logger = get_logger(__name__)
router = APIRouter(prefix="/models", tags=["Models"])


@router.get(
    "/{provider}",
    response_model=AIProviderModelsResponse,
    summary="List the models available from an AI provider",
)
async def list_provider_models(
    provider: AIProvider,
    base_url: str | None = Query(
        default=None,
        description="Address of the Ollama server or custom service. Ignored by the others.",
    ),
    x_provider_api_key: str | None = Header(
        default=None,
        description=(
            "API key typed in the settings form but not saved yet. "
            "Sent as a header, never in the URL, so it stays out of access logs. "
            "Without it, the key saved for this provider is used."
        ),
    ),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> AIProviderModelsResponse:
    preferences = await PreferenceRepository(db).get_by_user_id(uuid.UUID(user_id))
    api_key, resolved_base_url = ModelCatalogService.resolve_credentials(
        provider, preferences, x_provider_api_key, base_url
    )

    models = await ModelCatalogService().list_models(provider, api_key, resolved_base_url)
    return AIProviderModelsResponse(provider=provider, models=models)
