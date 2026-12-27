"""An AI service that cannot be used stops the analysis: no made-up score, no made-up advice."""

import httpx
import pytest
from langchain_core.messages import AIMessage

from app.agents.graph import analyse_graph
from app.agents.nodes import recommender, scorer
from app.agents.nodes.ats import compute_ats_node
from app.services.provider_service import ProviderService

SCORES = '{"score_competences": 71, "score_experience": 88, "reasoning": {"competences": "", "experience": ""}}'
ADVICE = '[{"type": "info", "title": "Titre", "description": "Texte", "impact": "low"}]'


def refused() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://llm.example.com")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(401, request=request))


class Llm:
    """Answers its script, one call after the other."""

    def __init__(self, script):
        self.script = iter(script)

    async def ainvoke(self, _messages):
        answer = next(self.script)
        if isinstance(answer, Exception):
            raise answer
        return AIMessage(content=answer)


@pytest.fixture
def with_answers(monkeypatch):
    def use(*script):
        llm = Llm(script)
        monkeypatch.setattr(ProviderService, "get_llm", staticmethod(lambda **_: llm))

    return use


def state(**extra) -> dict:
    return {
        "analyse_id": "a", "provider": "mistral", "model": "m", "api_key": "k", "language": "fr",
        "cv_text": "Python Docker", "job_text": "Python Docker Kafka", "stream_events": [], **extra,
    }


async def run() -> dict:
    final: dict = {}
    async for step in analyse_graph.astream(state()):
        for updates in step.values():
            final.update(updates)
    return final


async def test_a_refused_key_stops_the_analysis_at_the_comparison(with_answers):
    with_answers(refused())
    final = await run()
    assert (final["error"], final["failed_step"]) == ("key_rejected", "scoring")
    assert "score_global" not in final and "recommandations" not in final


async def test_a_failure_while_writing_the_advice_names_that_step(with_answers):
    with_answers(SCORES, httpx.ConnectError("down"))
    final = await run()
    assert (final["error"], final["failed_step"]) == ("unreachable", "recommendations")
    assert not any(e["type"] == "result" for e in final["stream_events"])


async def test_a_service_that_answers_runs_to_the_result(with_answers):
    with_answers(SCORES, ADVICE)
    final = await run()
    assert final["error"] is None
    assert final["stream_events"][-1]["type"] == "result"
    assert final["score_experience"] == 88


async def test_an_unusable_answer_still_gives_a_result(with_answers):
    """Small models do not always answer in JSON."""
    with_answers("je ne sais pas", "moi non plus")
    final = await run()
    assert final["error"] is None
    assert final["recommandations"] == recommender._FALLBACK_RECOMMENDATIONS["fr"]


async def test_general_advice_follows_the_language(with_answers):
    with_answers("no idea")
    updates = await recommender.generate_recommendations_node(state(language="en"))
    assert updates["recommandations"][0]["title"] == "Add missing keywords"


async def test_a_missing_model_setting_is_a_failure_too(monkeypatch):
    def broken(**_):
        raise RuntimeError("cannot be built")

    monkeypatch.setattr(ProviderService, "get_llm", staticmethod(broken))
    assert (await scorer.compute_score_node(state()))["error"] == "failed"


def test_the_words_the_offer_repeats_most_come_first():
    offer = "zookeeper zookeeper zookeeper " + " ".join(f"abc{chr(97 + i)}" for i in range(20))
    updates = compute_ats_node(state(cv_text="", job_text=offer))
    assert updates["keywords_missing"][0] == "zookeeper"
    assert len(updates["keywords_missing"]) == 15


def test_the_words_found_are_shown_before_the_end():
    updates = compute_ats_node(state())
    assert updates["stream_events"][-1]["data"]["keywords_found"] == ["python", "docker"]
