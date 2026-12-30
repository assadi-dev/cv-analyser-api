"""
The chat's context gauge: which model the thread runs on, how large its context
window is, and how much of it the next prompt takes.

The provider lookup is replaced by a recorder (it is covered in
tests/unit/test_model_catalog_service.py); the database is the real one, rolled
back after each test.
"""

import uuid

import pytest
from sqlalchemy import select

from app.api.v1.chat import get_chat_context
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.models.chat_conversation import ChatConversation
from app.models.preference import Preference
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.services.chat_context_service import ChatContextService
from app.services.model_catalog_service import ModelCatalogService
from app.services.provider_service import ProviderService
from tests.integration.test_chat_reasoning import thread as chat_thread  # noqa: F401  (a fixture)


class FakeCatalog:
    """Stands in for the provider call: answers one window, remembers what it was asked."""

    def __init__(self, window: int | None = 100_000):
        self.window = window
        self.calls: list[dict] = []

    async def context_window(self, provider, model, api_key="", base_url=""):
        self.calls.append(
            {"provider": provider, "model": model, "api_key": api_key, "base_url": base_url}
        )
        return self.window


async def usage(thread, *, window: int | None = 100_000, conversation: bool = True):
    catalog = FakeCatalog(window)
    result = await ChatContextService(thread.db, catalog).usage(
        thread.conversation.user_id, thread.conversation.id if conversation else None
    )
    return result, catalog


async def add_exchange(thread, *, size: int, turns: int = 1) -> None:
    repo = ChatConversationRepository(thread.db)
    for _ in range(turns):
        await repo.add_message(thread.conversation.id, role="assistant", content="a" * size)
        await repo.add_message(thread.conversation.id, role="user", content="b" * size)


# ---------------------------------------------------------------------------
# What it reports
# ---------------------------------------------------------------------------
async def test_reports_the_model_the_window_and_the_share_used(chat_thread):
    result, _ = await usage(chat_thread, window=100_000)

    assert (result.provider, result.model) == ("ollama", "gemma4:e4b")
    assert result.conversation_id == chat_thread.conversation.id
    assert result.context_window == 100_000
    assert result.used_tokens > 0
    assert result.usage_percent == round(result.used_tokens / 100_000 * 100, 1)


async def test_the_percentage_is_left_out_when_the_window_is_unknown(chat_thread):
    # OpenAI publishes no size, and a provider can be down: still show what is used.
    result, _ = await usage(chat_thread, window=None)

    assert result.context_window is None
    assert result.usage_percent is None
    assert result.used_tokens > 0


async def test_a_thread_over_its_window_is_reported_as_over_100(chat_thread):
    result, _ = await usage(chat_thread, window=100)

    assert result.usage_percent is not None and result.usage_percent > 100


async def test_the_thread_keeps_its_own_model_after_the_user_switches(chat_thread, test_user):
    # Preferences changed afterwards; the conversation still runs on what it started with.
    preference = (await chat_thread.db.execute(
        select(Preference).where(Preference.user_id == test_user.id)
    )).scalar_one()
    preference.ai_provider, preference.ai_model = "openai", "gpt-4o"
    await chat_thread.db.flush()

    result, catalog = await usage(chat_thread)

    assert (result.provider, result.model) == ("ollama", "gemma4:e4b")
    assert (catalog.calls[0]["provider"], catalog.calls[0]["model"]) == ("ollama", "gemma4:e4b")


# ---------------------------------------------------------------------------
# What it counts
# ---------------------------------------------------------------------------
async def test_the_cv_and_the_job_offer_count_before_any_message(chat_thread):
    bare = (await usage(chat_thread))[0].used_tokens
    chat_thread.conversation.cv_text = "Dev Python. " * 500
    await chat_thread.db.flush()

    heavier = (await usage(chat_thread))[0].used_tokens

    assert heavier > bare + 1000


async def test_messages_add_to_it(chat_thread):
    before = (await usage(chat_thread))[0].used_tokens
    await add_exchange(chat_thread, size=700)

    assert (await usage(chat_thread))[0].used_tokens > before + 300


async def test_it_drops_once_the_older_messages_are_in_the_recap(chat_thread):
    await add_exchange(chat_thread, size=2000, turns=3)
    full = (await usage(chat_thread))[0].used_tokens

    conversation = chat_thread.conversation
    conversation.summarized_up_to_seq = 5
    conversation.summary = {
        "goals": [{"text": "Le candidat cherche un mot-clé.", "sources": [0]}],
        "advice": [],
        "candidate_facts": [],
        "open_points": [],
    }
    await chat_thread.db.flush()

    compacted = (await usage(chat_thread))[0].used_tokens

    assert compacted < full / 2


async def test_it_never_counts_more_history_than_a_turn_would_send(chat_thread, monkeypatch):
    # The same ceiling as the real prompt: a 40-message thread is not counted in full.
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 3_000)
    monkeypatch.setattr(settings, "chat_reply_reserve_tokens", 500)
    await add_exchange(chat_thread, size=1500, turns=20)

    result, _ = await usage(chat_thread)

    assert result.used_tokens < 3_000


# ---------------------------------------------------------------------------
# No conversation yet
# ---------------------------------------------------------------------------
async def test_without_a_conversation_it_answers_for_the_saved_model_with_nothing_used(chat_thread):
    result, catalog = await usage(chat_thread, conversation=False)

    assert result.conversation_id is None
    assert (result.provider, result.model) == ("ollama", "gemma4:e4b")
    assert result.used_tokens == 0
    assert result.usage_percent == 0.0
    assert catalog.calls[0]["base_url"] == "http://ollama.lan:11434"


async def test_without_a_conversation_and_without_preferences_it_is_a_404(db_session, test_user):
    with pytest.raises(NotFoundError):
        await ChatContextService(db_session, FakeCatalog()).usage(test_user.id, None)


# ---------------------------------------------------------------------------
# Who may ask, and with which key
# ---------------------------------------------------------------------------
async def test_another_users_conversation_is_a_404(chat_thread, other_user):
    with pytest.raises(NotFoundError):
        await ChatContextService(chat_thread.db, FakeCatalog()).usage(
            other_user.id, chat_thread.conversation.id
        )


async def test_an_unknown_conversation_is_a_404(db_session, test_user):
    with pytest.raises(NotFoundError):
        await ChatContextService(db_session, FakeCatalog()).usage(test_user.id, uuid.uuid4())


async def test_the_key_saved_for_the_threads_provider_is_used_for_the_lookup(db_session, test_user):
    db_session.add(Preference(
        user_id=test_user.id, ai_provider="groq", ai_model="llama-3.3-70b-versatile",
        ai_api_key_encrypted=ProviderService.encrypt_api_key("gsk-saved"),
    ))
    conversation = ChatConversation(
        user_id=test_user.id, title="t", cv_text="cv", job_description="job",
        recommandations=[], ai_provider="groq", ai_model="llama-3.3-70b-versatile",
    )
    db_session.add(conversation)
    await db_session.flush()
    catalog = FakeCatalog()

    await ChatContextService(db_session, catalog).usage(test_user.id, conversation.id)

    assert catalog.calls[0]["api_key"] == "gsk-saved"


async def test_an_unreadable_saved_key_leaves_the_window_unknown_instead_of_failing(
    db_session, test_user
):
    db_session.add(Preference(
        user_id=test_user.id, ai_provider="groq", ai_model="m",
        ai_api_key_encrypted="not-a-fernet-token",
    ))
    conversation = ChatConversation(
        user_id=test_user.id, title="t", cv_text="cv", job_description="job",
        recommandations=[], ai_provider="groq", ai_model="m",
    )
    db_session.add(conversation)
    await db_session.flush()
    catalog = FakeCatalog(window=None)

    result = await ChatContextService(db_session, catalog).usage(test_user.id, conversation.id)

    assert catalog.calls[0]["api_key"] == ""
    assert result.context_window is None


async def test_a_key_saved_for_another_provider_is_not_sent_to_this_one(db_session, test_user):
    # The thread ran on groq; the user has since saved an OpenAI key.
    db_session.add(Preference(
        user_id=test_user.id, ai_provider="openai", ai_model="gpt-4o",
        ai_api_key_encrypted=ProviderService.encrypt_api_key("sk-openai"),
    ))
    conversation = ChatConversation(
        user_id=test_user.id, title="t", cv_text="cv", job_description="job",
        recommandations=[], ai_provider="groq", ai_model="m",
    )
    db_session.add(conversation)
    await db_session.flush()
    catalog = FakeCatalog()

    await ChatContextService(db_session, catalog).usage(test_user.id, conversation.id)

    assert catalog.calls[0]["api_key"] == ""


async def test_the_route_hands_the_gauge_back(chat_thread, monkeypatch):
    async def fixed_window(self, provider, model, api_key="", base_url=""):
        return 32_768

    monkeypatch.setattr(ModelCatalogService, "context_window", fixed_window)

    result = await get_chat_context(
        conversation_id=chat_thread.conversation.id,
        user_id=str(chat_thread.conversation.user_id),
        db=chat_thread.db,
    )

    assert result.context_window == 32_768
    assert result.model == "gemma4:e4b"
