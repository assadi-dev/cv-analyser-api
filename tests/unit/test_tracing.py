"""
The calls of an analysis as Langfuse receives them (decision-25): what can be
read there, and what never leaves the API.
"""

import json
import socket
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langfuse import Langfuse
from pydantic import ValidationError

from app.agents.graph import analyse_graph
from app.core import tracing
from app.core.config import Settings
from app.services.analyse_service import AnalyseService
from app.services.provider_service import ProviderService
from app.services.reasoning_service import ReasoningService
from tests.tracing_support import Sent, close_tracing, open_tracing, use_keys

KEY = "sk-SECRET-AI-KEY"
CV = "Développeuse CVSENTINEL, 3 ans, Django."
OFFER = "Développeur OFFERSENTINEL — FastAPI, Docker."
SCORES = '{"score_competences": 70, "score_experience": 60, "note": "ANSWERSENTINEL"}'
ADVICE = '[{"type": "info", "title": "ANSWERSENTINEL", "description": "ANSWERSENTINEL"}]'
USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
PRIVATE = (KEY, "CVSENTINEL", "OFFERSENTINEL", "ANSWERSENTINEL", "ERRORSENTINEL")


@pytest.fixture(autouse=True)
def _closed_afterwards():
    yield
    close_tracing()


@pytest.fixture
def sent(monkeypatch) -> Sent:
    return open_tracing(monkeypatch)


def answering(monkeypatch, *replies) -> None:
    """The model answers with each reply in turn; an error is raised."""
    queue = list(replies)

    class Model:
        async def ainvoke(self, messages, config=None):
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, AIMessage):
                return reply
            return AIMessage(content=reply, usage_metadata=USAGE)

    monkeypatch.setattr(ProviderService, "get_llm", lambda **kwargs: Model())


async def analyse(analyse_id: str = "analyse-1") -> dict:
    trace = tracing.start_trace("analyze-cv", key=analyse_id, provider="mistral", model="small")
    state = await analyse_graph.ainvoke({
        "trace": trace, "analyse_id": analyse_id, "cv_text": CV, "job_text": OFFER,
        "provider": "mistral", "model": "small", "api_key": KEY, "base_url": "",
        "language": "fr", "stream_events": [], "error": None, "failed_step": None,
    })
    trace.end(state.get("error") or tracing.OK)
    return state


def metadata(span, name: str):
    return json.loads(span.attributes[f"langfuse.observation.metadata.{name}"])


def outcomes(spans: list) -> list[str]:
    return [metadata(span, "outcome") for span in spans]


async def test_an_analysis_is_one_trace_found_by_its_id(sent, monkeypatch):
    answering(monkeypatch, SCORES, ADVICE)

    await analyse()

    spans = sent.spans()
    assert {format(s.context.trace_id, "032x") for s in spans} == {
        Langfuse.create_trace_id(seed="analyse-1")
    }
    assert sorted(s.name for s in spans) == sorted(
        [
            "analyze-cv",
            "parse-documents",
            "compute-ats-score",
            "score-cv",
            "generate-scores",
            "recommend-improvements",
            "generate-recommendations",
        ]
    )
    [call] = sent.named("generate-scores", "generation")
    [step] = sent.named("score-cv", "span")
    assert call.parent.span_id == step.context.span_id
    assert call.attributes["langfuse.observation.model.name"] == "small"
    assert metadata(call, "provider") == "mistral"
    assert json.loads(call.attributes["langfuse.observation.usage_details"]) == {
        "input": 100, "output": 20, "total": 120,
    }
    assert call.end_time >= call.start_time
    assert all(s.attributes["langfuse.environment"] == "development" for s in spans)


async def test_nothing_private_is_sent(sent, monkeypatch):
    answering(monkeypatch, "ANSWERSENTINEL, not JSON", SCORES, ADVICE)

    await analyse()

    everything = sent.everything()
    assert "generate-scores" in everything
    for private in PRIVATE:
        assert private not in everything


async def test_a_second_try_shows_beside_the_answer_that_could_not_be_read(sent, monkeypatch):
    answering(monkeypatch, "no scores", SCORES, ADVICE)

    await analyse()

    calls = sent.named("generate-scores", "generation")
    assert [metadata(c, "attempt") for c in calls] == [1, 2]
    assert outcomes(calls) == ["unusable_answer", "ok"]
    assert calls[0].attributes["langfuse.observation.level"] == "WARNING"


async def test_an_analysis_stopped_for_want_of_a_readable_answer(sent, monkeypatch):
    answering(monkeypatch, "no", "still no")

    await analyse()

    [root] = sent.named("analyze-cv")
    assert root.attributes["langfuse.observation.status_message"] == "unusable_answer"


async def test_a_service_that_fails_is_named_by_a_code_and_never_by_its_words(sent, monkeypatch):
    error = RuntimeError(f"401 ERRORSENTINEL {KEY} {CV}")
    error.status_code = 401
    answering(monkeypatch, error)

    await analyse()

    [call] = sent.named("generate-scores", "generation")
    [root] = sent.named("analyze-cv")
    for span in (call, root):
        assert span.attributes["langfuse.observation.status_message"] == "key_rejected"
        assert span.attributes["langfuse.observation.level"] == "ERROR"
    for private in PRIVATE:
        assert private not in sent.everything()


def shown(span, side: str):
    return json.loads(span.attributes[f"langfuse.observation.{side}"])


async def test_development_shows_what_each_step_reads_and_gives_but_never_the_key(monkeypatch):
    sent = open_tracing(monkeypatch, capture=True)
    answering(monkeypatch, SCORES, ADVICE)

    await analyse()

    [ats] = sent.named("compute-ats-score")
    [score] = sent.named("score-cv")
    [advice] = sent.named("recommend-improvements")
    assert shown(ats, "input") == {"cv_text": CV, "job_text": OFFER}
    assert "fastapi" in shown(ats, "output")["keywords_missing"]
    assert shown(score, "output")["score_competences"] == 70
    assert shown(advice, "output")["recommandations"][0]["title"] == "ANSWERSENTINEL"
    [call] = sent.named("generate-scores", "generation")
    assert [m["role"] for m in shown(call, "input")] == ["system", "user"]
    assert shown(call, "output") == {"role": "assistant", "content": SCORES}
    assert KEY not in sent.everything()


async def test_development_shows_the_thinking_apart_from_the_answer(monkeypatch):
    sent = open_tracing(monkeypatch, capture=True)
    thinking = {"reasoning_content": "THOUGHT"}
    answering(monkeypatch, AIMessage(content=SCORES, additional_kwargs=thinking), ADVICE)

    await analyse()

    [call] = sent.named("generate-scores", "generation")
    assert shown(call, "output")["content"] == [
        {"type": "thinking", "thinking": "THOUGHT"},
        {"type": "text", "text": SCORES},
    ]


@pytest.mark.parametrize(
    ("capture", "provider", "asked"),
    [(True, "ollama", True), (False, "ollama", False), (True, "anthropic", False)],
)
async def test_an_analysis_asks_for_the_thinking_only_where_it_costs_nothing(
    monkeypatch, capture, provider, asked
):
    async def can_think(self, provider, model, base_url=""):
        return True

    monkeypatch.setattr(ReasoningService, "supports_reasoning", can_think)
    open_tracing(monkeypatch, capture=capture)
    preference = SimpleNamespace(ai_provider=provider, ai_model="m", ai_base_url=None)

    assert await AnalyseService._shows_thinking(preference) is asked


async def test_without_the_keys_nothing_is_made_and_the_analysis_runs(monkeypatch):
    tracing.start()
    answering(monkeypatch, SCORES, ADVICE)

    state = await analyse()

    assert tracing._client is None
    assert state["score_competences"] == 70


async def test_a_langfuse_that_never_answers_slows_nothing(monkeypatch):
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen()
    use_keys(monkeypatch, base_url=f"http://127.0.0.1:{silent.getsockname()[1]}")
    # Sends at every span: the sending is under way while the analysis runs.
    tracing.start(flush_at=1)
    answering(monkeypatch, SCORES, ADVICE)

    started = time.monotonic()
    state = await analyse()
    took = time.monotonic() - started
    await tracing.stop()
    stopped = time.monotonic() - started - took
    silent.close()

    assert state["recommandations"]
    assert took < 1
    assert stopped < 6


def test_old_traces_are_deleted_in_batches():
    now = datetime(2027, 3, 1, tzinfo=UTC)
    asked, deleted = [], []

    class Observations:
        def get_many(self, **query):
            asked.append(query)
            first = query["cursor"] is None
            ids = [f"t{i:04}" for i in range(1000)] if first else ["t0000", "t1000"]
            cursor = "next" if query["cursor"] is None else None
            rows = [SimpleNamespace(trace_id=i) for i in ids]
            return SimpleNamespace(data=rows, meta=SimpleNamespace(cursor=cursor))

    class Traces:
        def delete_multiple(self, trace_ids):
            deleted.append(trace_ids)

    client = SimpleNamespace(api=SimpleNamespace(observations=Observations(), trace=Traces()))

    assert tracing.purge_old_traces(client, now) == 1001
    assert [len(batch) for batch in deleted] == [1000, 1]
    assert [query["cursor"] for query in asked] == [None, "next"]
    assert asked[0]["to_start_time"] == now - timedelta(days=28)


async def test_a_deletion_that_is_refused_is_logged_as_an_error(monkeypatch):
    errors = []

    async def stop_after_one_day(_seconds):
        monkeypatch.setattr(tracing, "_client", None)

    def refused(client, now):
        raise PermissionError("traces:delete")

    monkeypatch.setattr(tracing, "_client", object())
    monkeypatch.setattr(tracing, "purge_old_traces", refused)
    monkeypatch.setattr(tracing.asyncio, "sleep", stop_after_one_day)
    monkeypatch.setattr(tracing.logger, "error", lambda message, **kwargs: errors.append(message))

    await tracing.purge_daily()

    assert len(errors) == 1


@pytest.mark.parametrize(
    "settings",
    [
        {"langfuse_public_key": "pk"},
        {"langfuse_secret_key": "sk"},
        {
            "langfuse_capture_content": True,
            "environment": "production",
            "web_app_url": "https://a.test",
        },
    ],
)
def test_a_wrong_tracing_setup_is_refused_at_startup(settings):
    with pytest.raises(ValidationError):
        Settings(**{"langfuse_public_key": "", "langfuse_secret_key": "", **settings})


def test_cached_and_thinking_tokens_are_counted_once():
    """Langfuse prices each bucket: cached input and thinking leave input and output."""
    answer = AIMessage(
        content="",
        usage_metadata={
            "input_tokens": 100,
            "output_tokens": 50,
            "total_tokens": 150,
            "input_token_details": {"cache_read": 30},
            "output_token_details": {"reasoning": 20},
        },
    )
    assert tracing.usage_of(answer) == {
        "input": 70,
        "cache_read_input_tokens": 30,
        "output": 30,
        "output_reasoning_tokens": 20,
        "total": 150,
    }
