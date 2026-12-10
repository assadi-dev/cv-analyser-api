"""
A chat reply logs the tokens it cost: read from what the model reports, for
whichever provider the conversation uses.

The graph is replaced by a script (see test_chat_reasoning), so the whole of
stream_chat runs without a model; the script ends its "call" the way LangChain
does, by telling the callbacks it was given.
"""

import asyncio

import pytest
from langchain_core.messages.ai import UsageMetadata

from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.schemas.chat import ChatMessageResponse
from app.services.chat_agent_services import ChatAgentService
from tests.integration.test_chat_reasoning import (
    QUESTION,
    ScriptedGraph,
    answer,
    thinking,
)
from tests.integration.test_chat_reasoning import thread as chat_thread  # noqa: F401  (a fixture)


class RecordingLogger:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    def info(self, msg, *args, extra=None, **kwargs):
        self.records.append((msg % args if args else msg, extra or {}))

    def token_lines(self) -> list[tuple[str, dict]]:
        return [r for r in self.records if r[0].startswith("Tokens [")]


async def run_chat(thread) -> RecordingLogger:
    service = ChatAgentService(thread.db)
    service.logger = RecordingLogger()
    _ = [e async for e in service.stream_chat(thread.conversation, QUESTION, thread.user_seq)]
    return service.logger


async def test_a_reply_logs_the_tokens_the_model_reported(chat_thread, monkeypatch):  # noqa: F811  (the imported fixture)
    graph = ScriptedGraph(
        [answer("Ajoutez "), answer("Docker.")],
        usage=UsageMetadata(input_tokens=353, output_tokens=476, total_tokens=829),
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)

    logger = await run_chat(chat_thread)

    [(message, extra)] = logger.token_lines()
    assert message == "Tokens [chat] ollama/gemma4:e4b — in 353 | out 476 | total 829 | 1 call"
    assert extra["input_tokens"] == 353
    assert extra["output_tokens"] == 476
    assert extra["conversation_id"] == str(chat_thread.conversation.id)


async def test_the_graph_is_given_the_counter_through_its_config(chat_thread, monkeypatch):  # noqa: F811  (the imported fixture)
    graph = ScriptedGraph(
        [answer("Oui.")], usage=UsageMetadata(input_tokens=1, output_tokens=1, total_tokens=2)
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)

    await run_chat(chat_thread)

    # Without it the call inside the node would never be seen.
    assert len(graph.config["callbacks"]) == 1


async def test_a_provider_that_reports_nothing_is_logged_as_such(chat_thread, monkeypatch):  # noqa: F811  (the imported fixture)
    chat_thread.with_graph(
        monkeypatch, ScriptedGraph([answer("Oui.")], usage=None), can_think=False
    )

    logger = await run_chat(chat_thread)

    [(message, extra)] = logger.token_lines()
    assert "usage not reported by the provider" in message
    assert extra["usage_reported"] is False


# ---------------------------------------------------------------------------
# The tokens are kept on the message they were generated for
# ---------------------------------------------------------------------------
async def messages_of(thread):
    items, _ = await ChatConversationRepository(thread.db).list_messages(thread.conversation.id)
    return items


async def test_an_answer_stores_the_tokens_the_model_generated_for_it(chat_thread, monkeypatch):  # noqa: F811
    graph = ScriptedGraph(
        [answer("Ajoutez Docker.")],
        usage=UsageMetadata(input_tokens=353, output_tokens=476, total_tokens=829),
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)

    await chat_thread.frames()

    stored = await chat_thread.stored_answer()
    assert stored.output_tokens == 476
    # Not the prompt: input tokens belong to no message in particular.
    assert stored.reasoning_tokens == 0


async def test_the_tokens_spent_thinking_are_stored_apart_from_the_total(chat_thread, monkeypatch):  # noqa: F811
    graph = ScriptedGraph(
        [thinking("Je compare."), answer("Ajoutez Docker.")],
        usage=UsageMetadata(
            input_tokens=353,
            output_tokens=476,
            total_tokens=829,
            output_token_details={"reasoning": 300},
        ),
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=True)

    await chat_thread.frames()

    stored = await chat_thread.stored_answer()
    # reasoning is a part of what was generated, not on top of it.
    assert (stored.output_tokens, stored.reasoning_tokens) == (476, 300)


async def test_a_provider_that_reports_nothing_leaves_both_counts_at_zero(chat_thread, monkeypatch):  # noqa: F811
    chat_thread.with_graph(
        monkeypatch, ScriptedGraph([answer("Oui.")], usage=None), can_think=False
    )

    await chat_thread.frames()

    stored = await chat_thread.stored_answer()
    assert (stored.output_tokens, stored.reasoning_tokens) == (0, 0)


async def test_the_question_of_the_user_has_no_generated_tokens(chat_thread, monkeypatch):  # noqa: F811
    graph = ScriptedGraph(
        [answer("Oui.")], usage=UsageMetadata(input_tokens=10, output_tokens=20, total_tokens=30)
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)

    await chat_thread.frames()

    question, reply = await messages_of(chat_thread)
    assert (question.role, question.output_tokens, question.reasoning_tokens) == ("user", 0, 0)
    assert reply.output_tokens == 20


async def test_an_answer_cut_short_keeps_zero_when_the_call_never_ended(chat_thread, monkeypatch):  # noqa: F811
    graph = ScriptedGraph(
        [answer("Ajoutez ")],
        then_raise=asyncio.CancelledError(),
        usage=UsageMetadata(input_tokens=10, output_tokens=20, total_tokens=30),
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)

    with pytest.raises(asyncio.CancelledError):
        await chat_thread.frames()

    stored = await chat_thread.stored_answer()
    # An interrupted call reports nothing: 0 is the truth, not a guess.
    assert (stored.is_partial, stored.output_tokens, stored.reasoning_tokens) == (True, 0, 0)


async def test_the_history_returns_the_counts(chat_thread, monkeypatch):  # noqa: F811
    graph = ScriptedGraph(
        [answer("Oui.")],
        usage=UsageMetadata(
            input_tokens=10,
            output_tokens=20,
            total_tokens=30,
            output_token_details={"reasoning": 5},
        ),
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)
    await chat_thread.frames()

    response = ChatMessageResponse.model_validate(await chat_thread.stored_answer())

    assert (response.output_tokens, response.reasoning_tokens) == (20, 5)


async def test_copying_a_thread_copies_the_counts_too(chat_thread, monkeypatch):  # noqa: F811
    graph = ScriptedGraph(
        [answer("Oui.")],
        usage=UsageMetadata(
            input_tokens=10,
            output_tokens=20,
            total_tokens=30,
            output_token_details={"reasoning": 5},
        ),
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)
    await chat_thread.frames()
    repo = ChatConversationRepository(chat_thread.db)
    source = await repo.get_for_user_with_messages(
        chat_thread.conversation.id, chat_thread.conversation.user_id
    )

    copy = await repo.duplicate(source)

    items, _ = await repo.list_messages(copy.id)
    assert [(m.role, m.output_tokens, m.reasoning_tokens) for m in items] == [
        ("user", 0, 0),
        ("assistant", 20, 5),
    ]
