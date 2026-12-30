"""
Recommender node — generates personalized AI recommendations.

Uses the LLM to produce actionable, prioritized recommendations
based on the analysis results.
"""

import asyncio
from typing import Literal

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.output_parsers import JsonOutputParser
from pydantic import BaseModel, Field

from app.agents.state import LLM_ATTEMPTS, UNUSABLE_ANSWER, AnalyseState
from app.core.logging import get_logger
from app.core.tracing import NO_TRACE, OK, usage_of
from app.services import run_registry
from app.services.provider_service import ProviderService, provider_error_code

logger = get_logger(__name__)


class Recommendation(BaseModel):
    type: Literal["warning", "success", "info"] = Field(..., description="Type of recommendation")
    title: str = Field(..., description="Title of recommendation")
    description: str = Field(..., description="Description of recommendation")
    impact: Literal["high", "medium", "low"] = Field(..., description="Impact of recommendation")


# What the "Conseils" setting of the user asks for.
_DESCRIPTION_RULES = {
    "concise": "one sentence that says what to change, max 120 chars",
    "detailed": "what to change, why it matters for this offer, and an example of wording when it helps, max 400 chars",
}


def _build_recommender_system_prompt(language: str, detail: str = "detailed") -> str:
    lang = "French" if language == "fr" else "English"
    description_rule = _DESCRIPTION_RULES.get(detail, _DESCRIPTION_RULES["detailed"])
    return f"""You are an expert career coach and CV optimization specialist.
Based on the CV-job match analysis, generate clear, actionable recommendations.
IMPORTANT: All text fields (title, description) MUST be written in {lang}.

Respond ONLY with a valid JSON array of recommendation objects:
[
   {{
        "type": "warning|success|info",
        "title": "<short title in {lang} (max 60 chars)>",
        "description": "<in {lang}: {description_rule}>",
        "impact": "high|medium|low"
    }}
]

Rules:
- "warning": something missing or needing improvement
- "success": a strong point to highlight
- "info": a neutral tip or suggestion
- Sort by impact: high → medium → low
- Maximum 5 recommendations
- Be specific and actionable, not generic
- The candidate may not have what the offer asks for and the CV does not show.
  Say to add it only if they have really practised it, naming where; never to add
  it anyway, as theory or to pass a filter. Theoretical knowledge or mere
  exposure is not practice. Word no example as if they had it.
- Never invent a figure or a result, not even in an example: write [X] where the
  candidate must give their own, and claim no benefit the CV does not state."""


def _build_recommender_prompt(state: AnalyseState) -> str:
    missing = ", ".join(state.get("keywords_missing", [])[:10])
    return (
        f"=== ANALYSIS RESULTS ===\n"
        f"Global score: {state.get('score_global', 0)}/100\n"
        f"ATS score: {state.get('score_ats', 0)}/100\n"
        f"Skills score: {state.get('score_competences', 0)}/100\n"
        f"Experience score: {state.get('score_experience', 0)}/100\n\n"
        f"Missing keywords: {missing or 'None'}\n\n"
        f"=== JOB OFFER (excerpt) ===\n{state.get('job_text', '')[:1500]}\n\n"
        f"=== CV (excerpt) ===\n{state.get('cv_text', '')[:1500]}"
    )


def _read_recommendations(text: str) -> list[dict] | None:
    """
    The recommendations of an answer, or None when they cannot be read.

    Read as written first, then without bold marks: small models put them around
    values, which breaks the JSON.
    """
    for candidate in (text, text.replace("**", "")):
        try:
            parsed = JsonOutputParser().parse(candidate)
        except OutputParserException:
            continue
        if (
            isinstance(parsed, list)
            and parsed
            and all(
                isinstance(item, dict) and item.get("title") and item.get("description")
                for item in parsed
            )
        ):
            return parsed
    return None


async def generate_recommendations_node(state: AnalyseState) -> dict:
    """
    LangGraph node: generates AI-powered recommendations.

    A service that cannot be used stops the analysis. So does one that answers
    twice without readable recommendations: general advice written here would
    pass for the model's own.

    Args:
        state: Full pipeline state with all computed scores and keywords.

    Returns:
        State updates: recommendations list + SSE progress and result events —
        or only the error when no recommendation could be obtained.
    """
    language = state.get("language", "fr")

    # Built directly rather than through ChatPromptTemplate: from_messages()
    # keeps SystemMessage/HumanMessage instances literal, so a "{input}"
    # placeholder would reach the LLM as-is instead of carrying the analysis.
    messages = [
        SystemMessage(content=_build_recommender_system_prompt(language, state.get("recommendation_detail", "detailed"))),
        HumanMessage(content=_build_recommender_prompt(state)),
    ]

    recommandations = None
    for attempt in range(1, LLM_ATTEMPTS + 1):
        call = state.get("trace", NO_TRACE).generation(
            "generate-recommendations",
            provider=state["provider"],
            model=state["model"],
            attempt=attempt,
            messages=messages,
        )
        try:
            llm = ProviderService.get_llm(
                provider=state["provider"],
                model=state["model"],
                api_key=state["api_key"],
                base_url=state.get("base_url", ""),
                reasoning=state.get("reasoning", False),
            )
            answer = await llm.ainvoke(messages)
        except asyncio.CancelledError:
            # Otherwise never closed, and so never sent.
            call.end(run_registry.interruption())
            raise
        except Exception as exc:
            cause = provider_error_code(exc)
            logger.warning(
                "Recommender LLM call failed — analysis stopped",
                exc_info=exc,
                extra={
                    "provider": state.get("provider"),
                    "model": state.get("model"),
                    "cause": cause,
                },
            )
            call.end(cause)
            return {"error": cause, "failed_step": "recommendations"}

        recommandations = _read_recommendations(answer.text)
        call.end(
            OK if recommandations is not None else UNUSABLE_ANSWER,
            usage=usage_of(answer),
            answer=answer,
        )
        if recommandations is not None:
            break

        # The answer itself is not logged: it may quote the CV.
        logger.warning(
            "Recommender LLM answer without readable recommendations",
            extra={
                "provider": state.get("provider"),
                "model": state.get("model"),
                "attempt": attempt,
                "answer_length": len(answer.text),
            },
        )

    if recommandations is None:
        return {"error": UNUSABLE_ANSWER, "failed_step": "recommendations"}

    progress_event = {
        "type": "progress",
        "step": "recommendations",
        "progress": 90,
        "data": {"count": len(recommandations)},
    }

    result_event = {
        "type": "result",
        "score_global": state.get("score_global", 0),
        "score_ats": state.get("score_ats", 0),
        "score_competences": state.get("score_competences", 0),
        "score_experience": state.get("score_experience", 0),
        "keywords_found": state.get("keywords_found", []),
        "keywords_missing": state.get("keywords_missing", []),
        "recommandations": recommandations,
    }

    logger.info(
        "Recommender node executed",
        extra={"recommendations_count": len(recommandations)},
    )

    return {
        "recommandations": recommandations,
        "stream_events": state.get("stream_events", []) + [progress_event, result_event],
    }
