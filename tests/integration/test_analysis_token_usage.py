"""
An analysis logs the tokens its model calls cost, summed over the whole
pipeline — the scorer and the recommender both call the model, and each returns
only parsed JSON, so the usage can only be seen by a callback on the graph.

The graph is replaced by a script that ends two "calls" the way LangChain does,
by telling the callbacks it was given; the rest of the service runs for real.
"""

import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, LLMResult

from app.models.preference import Preference
from app.schemas.analyse import AnalyseRequest, AnalyseRequestTemporary
from app.services import analyse_service
from app.services.analyse_service import AnalyseService

CV = "Développeur Python, 3 ans, Django."
OFFER = "Développeur backend Python — FastAPI, Docker."


class ScriptedAnalysisGraph:
    def __init__(self, usages: list[UsageMetadata | None]):
        self.usages = usages
        self.config = None

    async def astream(self, state, config=None):
        self.config = config
        for usage in self.usages:
            for callback in (config or {}).get("callbacks", []):
                callback.on_llm_end(
                    LLMResult(
                        generations=[
                            [ChatGeneration(message=AIMessage(content="ok", usage_metadata=usage))]
                        ]
                    )
                )
        yield {"generate_recommendations": {"score_global": 70, "stream_events": []}}


class RecordingLogger:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    def info(self, msg, *args, extra=None, **kwargs):
        self.records.append((msg % args if args else msg, extra or {}))

    def warning(self, *args, **kwargs):
        pass

    def token_lines(self) -> list[tuple[str, dict]]:
        return [r for r in self.records if r[0].startswith("Tokens [")]


SCORER = UsageMetadata(input_tokens=120, output_tokens=30, total_tokens=150)
RECOMMENDER = UsageMetadata(input_tokens=200, output_tokens=80, total_tokens=280)


@pytest.fixture
async def analysis(db_session, test_user, monkeypatch):
    db_session.add(Preference(user_id=test_user.id, ai_provider="ollama", ai_model="gemma4:e4b"))
    await db_session.flush()
    logger = RecordingLogger()
    monkeypatch.setattr(analyse_service, "logger", logger)

    def with_graph(graph: ScriptedAnalysisGraph) -> ScriptedAnalysisGraph:
        monkeypatch.setattr(analyse_service, "analyse_graph", graph)
        return graph

    return type(
        "Analysis",
        (),
        {
            "db": db_session,
            "user": test_user,
            "logger": logger,
            "with_graph": staticmethod(with_graph),
        },
    )


async def test_an_analysis_logs_the_tokens_of_all_its_model_calls(analysis):
    graph = analysis.with_graph(ScriptedAnalysisGraph([SCORER, RECOMMENDER]))

    _ = [
        e
        async for e in AnalyseService(analysis.db).run_stream_candidature(
            user_id=analysis.user.id,
            candidature=None,
            request=AnalyseRequest(cv_text=CV, job_description=OFFER),
        )
    ]

    [(message, extra)] = analysis.logger.token_lines()
    assert message == "Tokens [analysis] ollama/gemma4:e4b — in 320 | out 110 | total 430 | 2 calls"
    assert extra["total_tokens"] == 430
    assert "analyse_id" in extra
    # The counter rides on the graph's config: the calls are inside its nodes.
    assert len(graph.config["callbacks"]) == 1


async def test_a_standalone_analysis_logs_its_tokens_too(analysis):
    analysis.with_graph(ScriptedAnalysisGraph([SCORER, RECOMMENDER]))

    _ = [
        e
        async for e in AnalyseService(analysis.db).run_stream_anonymous(
            user_id=analysis.user.id,
            request=AnalyseRequestTemporary(cv_text=CV, job_description=OFFER),
        )
    ]

    [(message, _extra)] = analysis.logger.token_lines()
    assert message == "Tokens [analysis] ollama/gemma4:e4b — in 320 | out 110 | total 430 | 2 calls"


async def test_a_provider_that_reports_nothing_is_logged_as_such(analysis):
    analysis.with_graph(ScriptedAnalysisGraph([None, None]))

    _ = [
        e
        async for e in AnalyseService(analysis.db).run_stream_candidature(
            user_id=analysis.user.id,
            candidature=None,
            request=AnalyseRequest(cv_text=CV, job_description=OFFER),
        )
    ]

    [(message, extra)] = analysis.logger.token_lines()
    assert "usage not reported by the provider (2 calls)" in message
    assert extra["usage_reported"] is False
