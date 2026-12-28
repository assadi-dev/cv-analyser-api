"""
An account without an AI service, or with half of one.

Nobody chose the service a new account used to be given, so the first analysis
failed on a model they had never heard of. Now it stays empty, and everything
that needs it says what is missing instead of calling anything.
"""

import uuid

import pytest
from sqlalchemy import select

from app.core.security import create_api_token
from app.models import Analyse, ChatConversation
from app.repositories.preference_repo import PreferenceRepository
from app.repositories.user_repo import UserRepository
from app.schemas.analyse import AnalyseRequestTemporary
from app.services.analyse_service import AnalyseService
from app.services.provider_service import ProviderService
from tests.integration.test_accounts import _no_attempt_yet, email, http, sign_up  # noqa: F401

# What is saved, what is missing.
INCOMPLETE = [
    (None, "service_missing"),
    ({"ai_provider": "openai", "ai_api_key": "sk-one"}, "model_missing"),
    ({"ai_provider": "openai", "ai_model": "gpt-4o"}, "key_missing"),
    ({"ai_provider": "ollama", "ai_model": "  "}, "model_missing"),
]


QUESTION = {"question": "Bonjour ?", "cv_text": "Jane Doe", "job_description": "Développeuse"}


@pytest.fixture(autouse=True)
def _no_service_is_called(monkeypatch):
    async def refuse(*args, **kwargs):
        raise AssertionError("No AI service should be called")

    monkeypatch.setattr(ProviderService, "test_connection", refuse)


@pytest.fixture
async def client(http, email):  # noqa: F811
    """Requests of a new account."""
    tokens = (await sign_up(http, email)).json()
    http.headers["Authorization"] = f"Bearer {tokens['access_token']}"
    return http


async def save(client, settings):
    if settings is not None:
        response = await client.put("/preferences/ai-provider", json=settings)
        assert response.status_code == 200, response.text


async def test_a_new_account_has_no_service(client):
    profile = (await client.get("/account/me")).json()
    assert [profile[key] for key in ("ai_provider", "ai_model", "ai_base_url")] == [None] * 3
    assert (profile["ai_configured"], profile["has_ai_key"]) == (False, False)
    preferences = (await client.get("/preferences/profile")).json()
    assert (preferences["ai_provider"], preferences["ai_model"]) == (None, None)


async def test_neither_has_one_made_by_the_former_exchange(db_session):
    user, _ = await UserRepository(db_session).get_or_create_from_session(
        email=f"{uuid.uuid4().hex}@example.com"
    )
    saved = await PreferenceRepository(db_session).create_settings(str(user.id))
    assert (saved.ai_provider, saved.ai_model, saved.ai_base_url) == (None, None, None)


@pytest.mark.parametrize(("settings", "missing"), INCOMPLETE)
class TestIncomplete:
    async def test_it_is_kept_but_not_ready(self, client, settings, missing):
        await save(client, settings)
        profile = (await client.get("/account/me")).json()
        assert profile["ai_provider"] == (settings or {}).get("ai_provider")
        assert profile["ai_configured"] is False
        assert (await client.get("/stats/setup")).json()["ai_configured"] is False

    async def test_the_test_says_what_is_missing(self, client, settings, missing):
        await save(client, settings)
        result = (await client.post("/preferences/ai-provider/test")).json()
        assert (result["success"], result["error_code"]) == (False, missing)
        if settings:
            draft = (await client.post("/preferences/ai-provider/test", json=settings)).json()
            assert (draft["success"], draft["error_code"]) == (False, missing)

    async def test_an_analysis_says_it_and_keeps_nothing(
        self, client, db_session, settings, missing
    ):
        await save(client, settings)
        # The route runs it on a session of its own, which does not see this one.
        account = uuid.UUID((await client.get("/account/me")).json()["id"])
        request = AnalyseRequestTemporary(cv_text="Jane Doe", job_description="Développeuse Python")
        events = [
            event
            async for event in AnalyseService(db_session).run_stream_anonymous(
                user_id=account, request=request
            )
        ]
        provider = (settings or {}).get("ai_provider")
        assert [event["type"] for event in events] == ["error"]
        assert (events[0]["cause"], events[0]["provider"]) == (missing, provider)
        assert (await db_session.execute(select(Analyse.id))).first() is None

    async def test_a_new_conversation_is_refused(self, client, db_session, settings, missing):
        await save(client, settings)
        response = await client.post("/chat/stream-chat-anonymously", json=QUESTION)
        error = response.json()["error"]
        assert (response.status_code, error["code"]) == (409, "AI_SERVICE_NOT_CONFIGURED")
        assert error["context"]["cause"] == missing
        assert (await db_session.execute(select(ChatConversation.id))).first() is None


async def test_the_memory_gauge_has_no_model_to_measure(client):
    response = await client.get("/chat/context")
    assert response.json()["error"]["context"]["cause"] == "service_missing"
    assert response.status_code == 409


@pytest.mark.parametrize(
    "settings",
    [
        {"ai_provider": "openai", "ai_model": "gpt-4o", "ai_api_key": "sk-one"},
        {"ai_provider": "ollama", "ai_model": "gemma4:e4b"},
    ],
)
async def test_a_whole_service_is_ready(client, settings):
    await save(client, settings)
    assert (await client.get("/stats/setup")).json()["ai_configured"] is True


async def test_a_service_can_be_completed_later(client):
    await save(client, {"ai_provider": "openai", "ai_api_key": "sk-one"})
    await save(client, {"ai_provider": "openai", "ai_model": "gpt-4o", "keep_ai_key": True})
    assert (await client.get("/account/me")).json()["ai_configured"] is True


async def test_the_welcome_window_is_seen_once_and_for_all(client):
    setup = (await client.get("/stats/setup")).json()
    assert (setup["has_title"], setup["welcome_seen"]) == (False, False)
    for _ in range(2):
        assert (await client.post("/preferences/welcome-seen")).status_code == 204
    assert (await client.get("/stats/setup")).json()["welcome_seen"] is True


async def test_the_title_is_known(client):
    body = {"first_name": "Jane", "last_name": "Doe", "professional_title": "Développeuse"}
    await client.patch("/preferences/profile", json=body)
    assert (await client.get("/stats/setup")).json()["has_title"] is True
    await client.patch("/preferences/profile", json=body | {"professional_title": None})
    assert (await client.get("/stats/setup")).json()["has_title"] is False


async def test_a_stranger_cannot_mark_it(http):  # noqa: F811
    http.headers["Authorization"] = f"Bearer {create_api_token(str(uuid.uuid4()))}"
    assert (await http.post("/preferences/welcome-seen")).status_code == 404
