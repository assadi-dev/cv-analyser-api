"""
Chat context gauge — which model the thread runs on and how much of its context
window the next prompt takes.

Two sources, kept apart: the window comes from the provider
(ModelCatalogService.context_window), the usage from the prompt we would send
(ChatAgentService.estimate_context_tokens). This only puts them side by side.
"""

import uuid

from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    AIServiceNotConfiguredError,
    BadRequestError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.repositories.preference_repo import PreferenceRepository
from app.schemas.chat import ChatContextUsage
from app.services.chat_agent_services import ChatAgentService
from app.services.model_catalog_service import ModelCatalogService

logger = get_logger(__name__)


class ChatContextService:
    def __init__(
        self, db: AsyncSession, catalog: ModelCatalogService | None = None
    ) -> None:
        self.db = db
        self.catalog = catalog or ModelCatalogService()

    async def usage(
        self, user_id: uuid.UUID, conversation_id: uuid.UUID | None
    ) -> ChatContextUsage:
        """
        Gauge for one conversation, or for the model a new one would start on.

        Raises:
            AIServiceNotConfiguredError: no service, or no model, was chosen yet.
            NotFoundError: the conversation does not exist or is not the user's,
                or there is no saved preference to take a model from.
        """
        preference = await PreferenceRepository(self.db).get_by_user_id(user_id)

        if conversation_id is None:
            if preference is None:
                raise NotFoundError(resource="Preference", resource_id=str(user_id))
            if not preference.ai_provider or not preference.ai_model:
                raise AIServiceNotConfiguredError(
                    preference.missing_ai_setting, preference.ai_provider
                )
            provider, model, used_tokens = preference.ai_provider, preference.ai_model, 0
        else:
            conversation = await ChatConversationRepository(self.db).get_for_user(
                conversation_id, user_id
            )
            if conversation is None:
                # 404 and not 403: a 403 would confirm another user's conversation exists.
                raise NotFoundError(
                    resource="ChatConversation", resource_id=str(conversation_id)
                )
            provider, model = conversation.ai_provider, conversation.ai_model
            used_tokens = await ChatAgentService(self.db).estimate_context_tokens(conversation)

        try:
            api_key, base_url = ModelCatalogService.resolve_credentials(
                provider, preference, None, None
            )
        except (BadRequestError, InvalidToken):
            # The saved key cannot be read any more: the window is just unknown.
            api_key, base_url = "", ""

        window = await self.catalog.context_window(provider, model, api_key, base_url)

        return ChatContextUsage(
            conversation_id=conversation_id,
            provider=provider,
            model=model,
            context_window=window,
            used_tokens=used_tokens,
            usage_percent=round(used_tokens / window * 100, 1) if window else None,
        )
