"""An answer takes the id its client chose, and can be stopped wherever it is."""

import asyncio
import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from langchain_core.messages import AIMessageChunk

from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.main import app
from app.models.preference import Preference
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.services import chat_agent_services, run_registry
from app.services.reasoning_service import ReasoningService
from tests.integration.test_chat_compaction import SameSession
from tests.tracing_support import close_tracing, open_tracing

QUESTION = "Quel mot-clé ajouter en priorité ?"
CANCELLED = "Traitement annulé par l'utilisateur"


class Graph:
    """Writes what it is told, then finishes or waits for ever."""

    def __init__(self, *words: str, waits: bool = True):
        self.words = words
        self.waits = waits
        self.reached = asyncio.Event()
        self.dropped = False

    async def astream(self, _state, stream_mode=None, config=None):
        for word in self.words:
            yield AIMessageChunk(content=word), {}
        self.reached.set()
        if self.waits:
            try:
                await asyncio.Event().wait()
            finally:
                # Where the real graph drops its call to the AI service.
                self.dropped = True


@pytest.fixture(autouse=True)
def _no_run_left_over():
    run_registry._runs.clear()


@pytest.fixture
async def api(db_session, test_user, monkeypatch):
    db_session.add(Preference(user_id=test_user.id, ai_provider="ollama", ai_model="m"))
    await db_session.commit()
    user_id = str(test_user.id)

    async def cannot_think(self, provider, model, base_url=""):
        return False

    async def session():
        yield db_session

    monkeypatch.setattr(ReasoningService, "supports_reasoning", cannot_think)
    monkeypatch.setattr(chat_agent_services, "AsyncSessionFactory", SameSession(db_session))
    monkeypatch.setitem(app.dependency_overrides, get_current_user_id, lambda: user_id)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def graph(monkeypatch):
    def use(*words: str, waits: bool = True) -> Graph:
        scripted = Graph(*words, waits=waits)
        monkeypatch.setattr(chat_agent_services, "agent_chat_graph", scripted)
        return scripted

    return use


async def ask(api, message_id, conversation_id=None) -> tuple[int, list[dict]]:
    body = {"question": QUESTION, "message_id": str(message_id)}
    if conversation_id:
        body["conversation_id"] = conversation_id
    else:
        body |= {"cv_text": "CV", "job_description": "Offre"}
    response = await api.post("/api/v1/chat/stream-chat-anonymously", json=body)
    lines = response.text.splitlines()
    events = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
    return response.status_code, events


async def stop(api, message_id) -> dict:
    return (await api.post(f"/api/v1/chat/messages/{message_id}/stop")).json()


async def thread(db, conversation_id) -> list[tuple[str, str, bool, bool]]:
    repo = ChatConversationRepository(db)
    messages, _ = await repo.list_messages(uuid.UUID(conversation_id))
    for message in messages:
        await db.refresh(message)
    return [(m.role, m.content, m.is_partial, m.is_cancelled) for m in messages]


async def ask_then_stop(api, scripted, message_id) -> tuple[dict, list[dict]]:
    stream = asyncio.create_task(ask(api, message_id))
    await asyncio.wait_for(scripted.reached.wait(), timeout=2)
    answer = await stop(api, message_id)
    _, events = await asyncio.wait_for(stream, timeout=2)
    return answer, events


async def test_stopping_keeps_what_was_received_as_cancelled(api, graph, db_session):
    writing, chosen = graph("Ajoutez ", "Docker"), uuid.uuid4()

    answer, events = await ask_then_stop(api, writing, chosen)

    assert answer == {"cancelled": True, "message": CANCELLED}
    assert [e["type"] for e in events] == ["start", "token", "token", "cancelled"]
    assert writing.dropped
    conversation_id = events[-1]["conversation_id"]
    assert await thread(db_session, conversation_id) == [
        ("user", QUESTION, False, False),
        ("assistant", "Ajoutez Docker", True, True),
    ]
    kept = await ChatConversationRepository(db_session).get_message(chosen)
    assert kept is not None


async def test_stopping_before_the_first_word_marks_the_question(api, graph, db_session):
    _, events = await ask_then_stop(api, graph(), uuid.uuid4())

    kept = await thread(db_session, events[-1]["conversation_id"])
    assert kept == [("user", QUESTION, False, True)]


async def test_asking_again_replaces_the_stopped_answer(api, graph, db_session):
    _, events = await ask_then_stop(api, graph("Ajou"), uuid.uuid4())
    conversation_id = events[-1]["conversation_id"]
    graph("Docker.", waits=False)

    _, again = await asyncio.wait_for(ask(api, uuid.uuid4(), conversation_id), timeout=2)

    assert again[-1]["type"] == "complete"
    assert await thread(db_session, conversation_id) == [
        ("user", QUESTION, False, False),
        ("assistant", "Docker.", False, False),
    ]


async def test_a_stop_that_overtakes_its_question_stops_it_as_it_starts(api, graph, db_session):
    graph("jamais")
    chosen = uuid.uuid4()

    assert (await stop(api, chosen))["cancelled"]
    _, events = await asyncio.wait_for(ask(api, chosen), timeout=2)

    assert [e["type"] for e in events] == ["cancelled"]
    assert await thread(db_session, events[-1]["conversation_id"]) == [
        ("user", QUESTION, False, True)
    ]


async def test_too_late_to_stop_a_whole_answer(api, graph):
    graph("Docker.", waits=False)
    chosen = uuid.uuid4()
    await ask(api, chosen)
    run_registry._runs.clear()  # long after: the run is forgotten, the message says it

    assert await stop(api, chosen) == {"cancelled": False, "message": None}


async def test_an_id_already_taken_is_refused(api, graph):
    graph("Docker.", waits=False)
    chosen = uuid.uuid4()
    await ask(api, chosen)

    status, events = await ask(api, chosen)

    assert (status, events) == (409, [])


async def test_a_stop_shows_in_langfuse_as_canceled(api, graph, monkeypatch):
    sent = open_tracing(monkeypatch)
    try:
        await ask_then_stop(api, graph("Ajou"), uuid.uuid4())
        outcomes = {
            span.name: json.loads(span.attributes["langfuse.observation.metadata.outcome"])
            for span in sent.spans()
        }
    finally:
        close_tracing()

    assert outcomes == {"answer-question": "canceled", "generate-answer": "canceled"}
