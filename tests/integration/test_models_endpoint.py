"""
GET /models/{provider}: how the endpoint picks credentials from the database
and the request, and what it hands back.

The provider call itself is covered in tests/unit/test_model_catalog_service.py,
so it is replaced here by a recorder.
"""

import pytest

from app.api.v1 import models as models_router
from app.api.v1.models import list_provider_models
from app.models.preference import Preference
from app.schemas.user import AIProviderModelsResponse
from app.services.provider_service import ProviderService


@pytest.fixture
def provider_calls(monkeypatch):
    """Replaces the real provider call and records what it was given."""
    calls: list[dict] = []

    async def fake_list_models(self, provider, api_key="", base_url=""):
        calls.append({"provider": provider, "api_key": api_key, "base_url": base_url})
        return ["model-a", "model-b"]

    monkeypatch.setattr(models_router.ModelCatalogService, "list_models", fake_list_models)
    return calls


async def save_preferences(db_session, user, **fields) -> None:
    db_session.add(Preference(user_id=user.id, **fields))
    await db_session.flush()


async def test_lists_models_with_the_key_saved_for_that_provider(
    db_session, test_user, provider_calls
):
    await save_preferences(
        db_session, test_user,
        ai_provider="openai",
        ai_model="gpt-4o",
        ai_api_key_encrypted=ProviderService.encrypt_api_key("sk-saved"),
    )

    result = await list_provider_models(
        provider="openai", base_url=None, x_provider_api_key=None,
        user_id=str(test_user.id), db=db_session,
    )

    assert result == AIProviderModelsResponse(provider="openai", models=["model-a", "model-b"])
    assert provider_calls == [{"provider": "openai", "api_key": "sk-saved", "base_url": ""}]


async def test_the_key_typed_in_the_form_is_used_for_an_unsaved_provider(
    db_session, test_user, provider_calls
):
    await save_preferences(
        db_session, test_user,
        ai_provider="openai",
        ai_model="gpt-4o",
        ai_api_key_encrypted=ProviderService.encrypt_api_key("sk-openai"),
    )

    await list_provider_models(
        provider="anthropic", base_url=None, x_provider_api_key="sk-ant-typed",
        user_id=str(test_user.id), db=db_session,
    )

    assert provider_calls[0]["api_key"] == "sk-ant-typed"


async def test_works_for_a_user_without_any_saved_preferences(
    db_session, test_user, provider_calls
):
    await list_provider_models(
        provider="ollama", base_url="http://localhost:11434", x_provider_api_key=None,
        user_id=str(test_user.id), db=db_session,
    )

    assert provider_calls == [{"provider": "ollama", "api_key": "", "base_url": "http://localhost:11434"}]
