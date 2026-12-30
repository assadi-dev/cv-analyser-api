"""The answers and summaries of a conversation, as Langfuse receives them."""

import asyncio
import json
import uuid

import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata

from app.models.chat_message import ChatMessage
from app.services.chat_compaction_service import ChatCompactionService, LLMTarget
from tests.integration.test_chat_reasoning import QUESTION, ScriptedGraph, answer, thinking
from tests.integration.test_chat_reasoning import thread as chat_thread  # noqa: F401  (a fixture)
from tests.tracing_support import close_tracing, open_tracing

USAGE = UsageMetadata(input_tokens=353, output_tokens=476, total_tokens=829)


@pytest.fixture
def sent(monkeypatch):
    yield open_tracing(monkeypatch)
    close_tracing()


class Summarizer:
    def __init__(self, *replies: str):
        self.replies = list(replies)

    async def ainvoke(self, messages, config=None):
        return AIMessage(content=self.replies.pop(0), usage_metadata=USAGE)


async def summarize(conversation_id: uuid.UUID, *replies: str) -> None:
    service = ChatCompactionService(llm_factory=lambda **kwargs: Summarizer(*replies))
    target = LLMTarget(provider="ollama", model="gemma4:e4b", api_key="sk-SECRET-AI-KEY")
    span = [ChatMessage(seq=0, role="user", content="CHATSENTINEL", is_partial=False)]
    await service._summarize(target, span, "fr", conversation_id)


async def test_answers_and_summaries_are_grouped_by_conversation(sent, chat_thread, monkeypatch):  # noqa: F811
    conversation_id = chat_thread.conversation.id
    chat_thread.with_graph(
        monkeypatch, ScriptedGraph([answer("ANSWERSENTINEL")], usage=USAGE), can_think=False
    )

    await chat_thread.frames()
    await summarize(conversation_id, "not json", json.dumps({"goals": []}))

    spans = sent.spans()
    assert {s.attributes["session.id"] for s in spans} == {str(conversation_id)}
    [call] = sent.named("generate-answer", "generation")
    assert json.loads(call.attributes["langfuse.observation.usage_details"])["output"] == 476
    assert "langfuse.observation.completion_start_time" in call.attributes
    tries = sent.named("generate-summary", "generation")
    assert [json.loads(t.attributes["langfuse.observation.metadata.outcome"]) for t in tries] == [
        "unusable_answer", "ok",
    ]
    assert len({s.context.trace_id for s in spans}) == 2
    for private in (QUESTION, "ANSWERSENTINEL", "CHATSENTINEL", "sk-SECRET-AI-KEY"):
        assert private not in sent.everything()


async def test_an_answer_the_user_cuts_short_is_followed_too(sent, chat_thread, monkeypatch):  # noqa: F811
    class CutShort(ScriptedGraph):
        async def astream(self, state, stream_mode=None, config=None):
            yield answer("Ajou"), {}
            raise asyncio.CancelledError

    chat_thread.with_graph(monkeypatch, CutShort([], usage=None), can_think=False)

    with pytest.raises(asyncio.CancelledError):
        await chat_thread.frames()

    spans = sent.named("answer-question") + sent.named("generate-answer")
    assert len(spans) == 2
    for span in spans:
        assert span.attributes["langfuse.observation.status_message"] == "interrupted"
        assert span.attributes["session.id"] == str(chat_thread.conversation.id)
    assert "Ajou" not in sent.everything()


async def test_in_development_the_trace_shows_the_question_and_the_answer(
    monkeypatch,
    chat_thread,  # noqa: F811
):
    """With content allowed (development only), the trace reads at a glance."""
    sent = open_tracing(monkeypatch, capture=True)
    try:
        chat_thread.with_graph(
            monkeypatch,
            ScriptedGraph([thinking("Je compare."), answer("Une réponse")], usage=USAGE),
            can_think=True,
        )
        await chat_thread.frames()

        [root] = sent.named("answer-question")
        assert root.attributes["langfuse.observation.input"] == QUESTION
        assert root.attributes["langfuse.observation.output"] == "Une réponse"
        [call] = sent.named("generate-answer", "generation")
        system, question = json.loads(call.attributes["langfuse.observation.input"])
        assert "Dev backend Python" in system["content"]
        assert question == {"role": "user", "content": QUESTION}
        assert json.loads(call.attributes["langfuse.observation.output"])["content"] == [
            {"type": "thinking", "thinking": "Je compare."},
            {"type": "text", "text": "Une réponse"},
        ]
    finally:
        close_tracing()
