"""An AI service that cannot be used stops the analysis: no made-up score, no made-up advice."""

import httpx
import pytest
from langchain_core.messages import AIMessage

from app.agents.graph import analyse_graph
from app.agents.nodes import scorer
from app.agents.nodes.ats import compute_ats_node
from app.services.provider_service import ProviderService

SCORES = '{"score_competences": 71, "score_experience": 88}'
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


@pytest.mark.parametrize(
    "answer",
    [
        # Seen live: bold marks around an explanation nobody asked for any more.
        '```json\n{"score_competences": 85, "score_experience": 90,\n'
        ' "reasoning": {"competences": **"Bon socle", "experience": "ok"}}\n```',
        '{**"score_competences"**: **85**, "score_experience": "90"}',
        'score_competences: 85\nscore_experience: 90',
        '{"score_competences": 85.0, "score_experience": 90, "note": }',
    ],
)
async def test_scores_are_read_from_a_broken_answer(with_answers, answer):
    with_answers(answer, ADVICE)
    final = await run()
    assert (final["score_competences"], final["score_experience"]) == (85, 90)


async def test_an_answer_without_scores_is_asked_again(with_answers):
    with_answers("je ne sais pas", SCORES, ADVICE)
    final = await run()
    assert final["error"] is None
    assert final["score_competences"] == 71


@pytest.mark.parametrize(
    "answer",
    [
        "je ne sais pas",
        '{"score_competences": 85}',
        '{"score_competences": "<integer 0-100>", "score_experience": "<integer 0-100>"}',
        "[85, 90]",
    ],
)
async def test_no_score_is_made_up_when_none_can_be_read(with_answers, answer):
    with_answers(answer, answer)
    final = await run()
    assert (final["error"], final["failed_step"]) == ("unusable_answer", "scoring")
    assert "score_global" not in final and "recommandations" not in final


@pytest.mark.parametrize(
    "answer",
    [
        "moi non plus",
        "[]",
        '["Ajoutez Kafka"]',
        '[{"type": "info", "impact": "low"}]',
        '{"title": "Titre", "description": "Texte"}',
    ],
)
async def test_no_advice_is_made_up_when_none_can_be_read(with_answers, answer):
    with_answers(SCORES, answer, answer)
    final = await run()
    assert (final["error"], final["failed_step"]) == ("unusable_answer", "recommendations")
    assert not any(e["type"] == "result" for e in final["stream_events"])
    assert not final.get("recommandations")


async def test_unreadable_advice_is_asked_again(with_answers):
    with_answers(SCORES, "moi non plus", ADVICE)
    final = await run()
    assert final["error"] is None
    assert final["recommandations"][0]["title"] == "Titre"


async def test_bold_marks_do_not_lose_the_advice(with_answers):
    with_answers(SCORES, '[{"type": "info", "title": **"Titre"**, "description": "Texte"}]')
    final = await run()
    assert final["recommandations"][0]["title"] == "Titre"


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
