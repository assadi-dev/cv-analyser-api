"""
A model's thinking travels with its answer: streamed as `reasoning` frames,
stored on the message, returned by the history, and copied with the thread.

The graph is replaced by a script of chunks shaped like the real ones, so the
whole of stream_chat runs — frames, persistence, history — without a model.
"""

import asyncio

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, LLMResult

from app.models.chat_conversation import ChatConversation
from app.models.preference import Preference
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.schemas.chat import ChatMessageResponse
from app.services import chat_agent_services
from app.services.chat_agent_services import ChatAgentService
from app.services.reasoning_service import ReasoningService

QUESTION = "Quel mot-clé ajouter en priorité ?"


def thinking(text: str) -> AIMessageChunk:
    return AIMessageChunk(
        content="",
        additional_kwargs={"reasoning_content": text},
        response_metadata={"model_provider": "ollama"},
    )


def answer(text: str) -> AIMessageChunk:
    return AIMessageChunk(content=text, response_metadata={"model_provider": "ollama"})


class ScriptedGraph:
    """Stands in for the LangGraph agent: plays its script, remembers the state it got."""

    def __init__(
        self,
        script,
        then_raise: BaseException | None = None,
        *,
        usage: UsageMetadata | None = None,
    ):
        self.script = script
        self.then_raise = then_raise
        # What the model reports when its call ends; None when it reports nothing.
        self.usage = usage
        self.state = None
        self.config = None

    async def astream(self, state, stream_mode, config=None):
        self.state = state
        self.config = config
        # LangGraph also re-emits the question: the service has to skip it.
        yield HumanMessage(content=state["user_message"]), {}
        for chunk in self.script:
            yield chunk, {}
        if self.then_raise:
            raise self.then_raise
        # The model's call ends: LangChain tells every callback of the graph config.
        for callback in (config or {}).get("callbacks", []):
            callback.on_llm_end(
                LLMResult(
                    generations=[
                        [ChatGeneration(message=AIMessage(content="ok", usage_metadata=self.usage))]
                    ]
                )
            )


class SameSession:
    """_persist_reply writes through its own session; hand it the test's, which is rolled back."""

    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
async def thread(db_session, test_user, monkeypatch):
    """A user with an Ollama preference and a conversation whose question is already stored."""
    db_session.add(
        Preference(
            user_id=test_user.id,
            ai_provider="ollama",
            ai_model="gemma4:e4b",
            ai_base_url="http://ollama.lan:11434",
        )
    )
    conversation = ChatConversation(
        user_id=test_user.id,
        title=QUESTION,
        cv_text="Dev Python",
        job_description="Dev backend Python",
        score_global=62,
        recommandations=[],
        ai_provider="ollama",
        ai_model="gemma4:e4b",
    )
    db_session.add(conversation)
    await db_session.flush()
    repo = ChatConversationRepository(db_session)
    question = await repo.add_message(conversation.id, role="user", content=QUESTION)
    monkeypatch.setattr(chat_agent_services, "AsyncSessionFactory", SameSession(db_session))
    return SimpleThread(db_session, conversation, question.seq)


class SimpleThread:
    def __init__(self, db, conversation, user_seq):
        self.db = db
        self.conversation = conversation
        self.user_seq = user_seq

    def with_graph(self, monkeypatch, graph: ScriptedGraph, *, can_think: bool):
        monkeypatch.setattr(chat_agent_services, "agent_chat_graph", graph)

        async def supports_reasoning(self, provider, model, base_url=""):
            return can_think

        monkeypatch.setattr(ReasoningService, "supports_reasoning", supports_reasoning)

    async def frames(self) -> list[dict]:
        service = ChatAgentService(self.db)
        return [e async for e in service.stream_chat(self.conversation, QUESTION, self.user_seq)]

    async def stored_answer(self):
        items, _ = await ChatConversationRepository(self.db).list_messages(self.conversation.id)
        return items[-1]


async def test_a_thinking_model_streams_its_thought_before_its_answer(thread, monkeypatch):
    thread.with_graph(
        monkeypatch,
        ScriptedGraph(
            [thinking("Je compare "), thinking("le CV."), answer("Ajoutez "), answer("Docker.")]
        ),
        can_think=True,
    )

    frames = await thread.frames()

    assert [f["type"] for f in frames] == [
        "start",
        "reasoning",
        "reasoning",
        "token",
        "token",
        "complete",
    ]
    reasoning_frames = [f for f in frames if f["type"] == "reasoning"]
    assert [f["data"]["chunk"] for f in reasoning_frames] == ["Je compare ", "le CV."]
    # The thought so far, so a client that missed a frame is not left with a hole.
    assert [f["data"]["reasoning"] for f in reasoning_frames] == [
        "Je compare ",
        "Je compare le CV.",
    ]
    complete = frames[-1]
    assert complete["message"] == "Ajoutez Docker."
    assert complete["data"]["reasoning"] == "Je compare le CV."


async def test_token_frames_do_not_repeat_the_thought(thread, monkeypatch):
    thread.with_graph(
        monkeypatch, ScriptedGraph([thinking("Je réfléchis."), answer("Oui.")]), can_think=True
    )

    frames = await thread.frames()

    token = next(f for f in frames if f["type"] == "token")
    assert "reasoning" not in token["data"]


async def test_the_thought_is_stored_with_the_answer_and_returned_by_the_history(
    thread, monkeypatch
):
    thread.with_graph(
        monkeypatch,
        ScriptedGraph([thinking("Je compare."), answer("Ajoutez Docker.")]),
        can_think=True,
    )

    await thread.frames()

    stored = await thread.stored_answer()
    assert (stored.role, stored.content, stored.reasoning) == (
        "assistant",
        "Ajoutez Docker.",
        "Je compare.",
    )
    assert ChatMessageResponse.model_validate(stored).reasoning == "Je compare."


async def test_a_model_that_does_not_think_keeps_the_frames_it_always_had(thread, monkeypatch):
    thread.with_graph(
        monkeypatch, ScriptedGraph([answer("Ajoutez "), answer("Docker.")]), can_think=False
    )

    frames = await thread.frames()

    assert [f["type"] for f in frames] == ["start", "token", "token", "complete"]
    assert all("reasoning" not in f["data"] for f in frames)
    stored = await thread.stored_answer()
    assert stored.reasoning is None
    assert ChatMessageResponse.model_validate(stored).reasoning is None


async def test_the_graph_is_told_whether_to_think_and_where_the_server_is(thread, monkeypatch):
    graph = ScriptedGraph([answer("Ok.")])
    thread.with_graph(monkeypatch, graph, can_think=True)

    await thread.frames()

    assert graph.state["reasoning"] is True
    assert graph.state["base_url"] == "http://ollama.lan:11434"


async def test_the_model_is_not_asked_to_think_when_it_cannot(thread, monkeypatch):
    graph = ScriptedGraph([answer("Ok.")])
    thread.with_graph(monkeypatch, graph, can_think=False)

    await thread.frames()

    assert graph.state["reasoning"] is False


async def test_a_client_leaving_mid_answer_keeps_what_was_shown_thought_included(
    thread, monkeypatch
):
    graph = ScriptedGraph(
        [thinking("Je compare."), answer("Ajoutez ")], then_raise=asyncio.CancelledError()
    )
    thread.with_graph(monkeypatch, graph, can_think=True)

    with pytest.raises(asyncio.CancelledError):
        await thread.frames()

    stored = await thread.stored_answer()
    assert (stored.content, stored.is_partial, stored.reasoning) == (
        "Ajoutez ",
        True,
        "Je compare.",
    )


async def test_copying_a_thread_copies_the_thought_too(thread, monkeypatch):
    thread.with_graph(
        monkeypatch,
        ScriptedGraph([thinking("Je compare."), answer("Ajoutez Docker.")]),
        can_think=True,
    )
    await thread.frames()
    repo = ChatConversationRepository(thread.db)
    source = await repo.get_for_user_with_messages(
        thread.conversation.id, thread.conversation.user_id
    )

    copy = await repo.duplicate(source)

    items, _ = await repo.list_messages(copy.id)
    assert [(m.role, m.reasoning) for m in items] == [("user", None), ("assistant", "Je compare.")]
    assert copy.id != thread.conversation.id
