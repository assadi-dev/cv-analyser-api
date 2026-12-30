"""A question whose answer was lost can be asked again without being stored twice."""

import pytest

from app.models.chat_conversation import ChatConversation
from app.models.preference import Preference
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.schemas.chat import ChatStreamRequest
from app.services.chat_agent_services import ChatAgentService

QUESTION = "Quel mot-clé ajouter en priorité ?"


@pytest.fixture
async def thread(db_session, test_user):
    db_session.add(Preference(user_id=test_user.id, ai_provider="ollama", ai_model="m"))
    conversation = ChatConversation(
        user_id=test_user.id, title=QUESTION, cv_text="", job_description="", score_global=62,
        recommandations=[], ai_provider="ollama", ai_model="m", message_count=0,
    )
    db_session.add(conversation)
    await db_session.flush()
    return conversation


async def ask(db, user, conversation, question=QUESTION) -> tuple[int, list[tuple[str, str]]]:
    _, seq = await ChatAgentService(db).open_conversation(
        user.id, ChatStreamRequest(conversation_id=conversation.id, question=question)
    )
    messages, _ = await ChatConversationRepository(db).list_messages(conversation.id)
    return seq, [(m.role, m.content) for m in messages]


async def test_a_lost_answer_is_asked_for_again(db_session, test_user, thread):
    first, _ = await ask(db_session, test_user, thread)
    second, messages = await ask(db_session, test_user, thread)
    assert second == first
    assert messages == [("user", QUESTION)]
    assert thread.message_count == 1


async def test_an_answer_cut_short_gives_way_to_the_whole_one(db_session, test_user, thread):
    await ask(db_session, test_user, thread)
    repo = ChatConversationRepository(db_session)
    await repo.add_message(thread.id, role="assistant", content="Ajou", is_partial=True)
    await repo.touch(thread, message_delta=1)

    seq, messages = await ask(db_session, test_user, thread)

    assert messages == [("user", QUESTION)]
    assert (seq, thread.message_count) == (0, 1)
    # The place it leaves is free for the new answer.
    assert await repo.next_seq(thread.id) == 1


async def test_a_question_that_was_answered_can_be_asked_twice(db_session, test_user, thread):
    await ask(db_session, test_user, thread)
    await ChatConversationRepository(db_session).add_message(
        thread.id, role="assistant", content="Docker."
    )
    _, messages = await ask(db_session, test_user, thread)
    assert [role for role, _ in messages] == ["user", "assistant", "user"]


async def test_another_question_is_added_as_usual(db_session, test_user, thread):
    await ask(db_session, test_user, thread)
    _, messages = await ask(db_session, test_user, thread, "Et Kafka ?")
    assert messages == [("user", QUESTION), ("user", "Et Kafka ?")]
