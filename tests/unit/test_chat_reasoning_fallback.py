"""
The chat node asks for reasoning, and falls back to a plain answer when the
provider refuses the request itself — but never once an answer has started.
"""

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessageChunk

from app.agents import agent_chat
from app.agents.agent_chat import resume_recommendation_node


def chat_state(*, reasoning: bool) -> dict:
    return {
        "language": "fr",
        "provider": "anthropic",
        "model": "claude-sonnet-4-5",
        "api_key": "sk-test",
        "base_url": "http://ollama.lan:11434",
        "reasoning": reasoning,
        "recommendations": "- Ajouter Docker",
        "score": "62",
        "job_description": "Dev backend",
        "cv": "Dev Python",
        "messages": [],
        "user_message": "Que faire ?",
    }


class FakeLLM:
    """Streams `chunks`, then raises `error` if there is one."""

    def __init__(self, chunks: list[str], error: Exception | None = None):
        self.chunks = chunks
        self.error = error

    async def astream(self, messages):
        for text in self.chunks:
            yield AIMessageChunk(content=text)
        if self.error:
            raise self.error


@pytest.fixture
def llms(monkeypatch):
    """Queue of LLMs handed out by get_llm, and the arguments it was called with."""
    queue: list[FakeLLM] = []
    calls: list[dict] = []

    def get_llm(**kwargs):
        calls.append(kwargs)
        return queue.pop(0)

    monkeypatch.setattr(agent_chat, "ProviderService", SimpleNamespace(get_llm=get_llm))
    return SimpleNamespace(queue=queue, calls=calls)


async def answer_of(state) -> str:
    result = await resume_recommendation_node(state)
    return result["messages"][-1].content


async def test_reasoning_is_requested_and_the_server_url_is_forwarded(llms):
    llms.queue.append(FakeLLM(["Ajoutez ", "Docker."]))

    assert await answer_of(chat_state(reasoning=True)) == "Ajoutez Docker."

    assert [c["reasoning"] for c in llms.calls] == [True]
    assert llms.calls[0]["base_url"] == "http://ollama.lan:11434"


async def test_a_plain_chat_never_asks_for_reasoning(llms):
    llms.queue.append(FakeLLM(["Ok."]))

    await answer_of(chat_state(reasoning=False))

    assert [c["reasoning"] for c in llms.calls] == [False]


async def test_a_refused_request_is_asked_again_without_reasoning(llms):
    llms.queue.extend(
        [
            FakeLLM([], error=RuntimeError("400: thinking not supported")),
            FakeLLM(["Ajoutez Docker."]),
        ]
    )

    assert await answer_of(chat_state(reasoning=True)) == "Ajoutez Docker."

    assert [c["reasoning"] for c in llms.calls] == [True, False]


async def test_a_failure_after_the_answer_started_is_not_retried(llms):
    # Retrying would send the start of the answer twice.
    llms.queue.append(FakeLLM(["Ajoutez "], error=RuntimeError("connection lost")))

    with pytest.raises(RuntimeError, match="connection lost"):
        await answer_of(chat_state(reasoning=True))

    assert len(llms.calls) == 1


async def test_a_refusal_without_reasoning_is_raised_not_retried(llms):
    llms.queue.append(FakeLLM([], error=RuntimeError("401: bad key")))

    with pytest.raises(RuntimeError, match="bad key"):
        await answer_of(chat_state(reasoning=False))

    assert len(llms.calls) == 1


async def test_a_failure_that_also_hits_the_retry_is_raised(llms):
    llms.queue.extend(
        [
            FakeLLM([], error=RuntimeError("401: bad key")),
            FakeLLM([], error=RuntimeError("401: bad key")),
        ]
    )

    with pytest.raises(RuntimeError, match="bad key"):
        await answer_of(chat_state(reasoning=True))

    assert [c["reasoning"] for c in llms.calls] == [True, False]
