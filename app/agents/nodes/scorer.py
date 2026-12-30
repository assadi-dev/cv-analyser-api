"""
Scorer node — computes semantic matching scores using the LLM.

Uses the configured AI provider to semantically evaluate:
- Technical skills match
- Experience relevance
- Computes a weighted global score
"""

import asyncio
import re

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.output_parsers import JsonOutputParser

from app.agents.state import LLM_ATTEMPTS, UNUSABLE_ANSWER, AnalyseState
from app.core.logging import get_logger
from app.core.tracing import NO_TRACE, OK, usage_of
from app.services import run_registry
from app.services.provider_service import ProviderService, provider_error_code

logger = get_logger(__name__)

# What a model may wrap a key or its value in: spaces, quotes, bold marks.
_MARKS = r"""[\s"'*`]*"""

# Only the two numbers: every word asked on top is one more way to break the JSON.
_SYSTEM_PROMPT = """You are an expert HR analyst and ATS specialist.
Your task is to analyze the match between a CV and a job offer.

Respond ONLY with a valid JSON object in this exact format, with no explanation and no markdown:
{"score_competences": <integer 0-100>, "score_experience": <integer 0-100>}

Scoring guidelines:
- score_competences: How well the technical skills in the CV match the job requirements
- score_experience: How relevant the years and type of experience are to the role
- 0 = no match, 50 = partial match, 80+ = strong match, 100 = perfect match"""


def _build_scorer_prompt(cv_text: str, job_text: str) -> str:
    return (
        f"=== JOB OFFER ===\n{job_text}\n\n"
        f"=== CANDIDATE CV ===\n{cv_text}"
    )


def _coerce_score(value: object) -> int | None:
    """
    Converts an LLM-provided score into a clamped 0-100 integer.

    LLMs sometimes answer with "85", 85.0, or the literal schema placeholder
    "<integer 0-100>". Anything that is not a number is rejected, so that it is
    not mistaken for a score of 0.

    Args:
        value: Raw value taken from the parsed JSON response.

    Returns:
        Integer in 0-100, or None if the value is not a usable number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        score = round(float(value))
    except ValueError:
        return None
    return max(0, min(100, score))


def _find_score(text: str, name: str) -> int | None:
    """The number written after a key, whatever surrounds it: quotes, bold marks."""
    found = re.search(rf"{name}{_MARKS}[:=]{_MARKS}(\d+(?:\.\d+)?)", text)
    return _coerce_score(found.group(1)) if found else None


def _read_scores(text: str) -> tuple[int, int] | None:
    """
    The two scores of an answer, or None when one of them cannot be read.

    Read as JSON first. Small models often break the JSON around scores they did
    give, so each one is then looked for in the text itself.
    """
    try:
        parsed = JsonOutputParser().parse(text)
    except OutputParserException:
        parsed = None

    scores = []
    for name in ("score_competences", "score_experience"):
        score = _coerce_score(parsed.get(name)) if isinstance(parsed, dict) else None
        if score is None:
            score = _find_score(text, name)
        if score is None:
            return None
        scores.append(score)
    return scores[0], scores[1]


def compute_global_score(
    score_ats: int,
    score_competences: int,
    score_experience: int,
) -> int:
    """
    Computes a weighted global matching score.

    Weights:
    - ATS score:       30%
    - Competences:     45%
    - Experience:      25%

    Args:
        score_ats:          ATS keyword match score (0-100).
        score_competences:  Technical skills score (0-100).
        score_experience:   Experience relevance score (0-100).

    Returns:
        Weighted global score as integer 0-100.
    """
    return round(
        score_ats * 0.30
        + score_competences * 0.45
        + score_experience * 0.25
    )


async def compute_score_node(state: AnalyseState) -> dict:
    """
    LangGraph node: uses LLM to compute semantic scores.

    Calls the configured AI provider to semantically evaluate
    skill and experience alignment.

    A service that cannot be used (refused key, unreachable, ...) stops the
    analysis. So does one that answers twice without readable scores: a score
    computed here would pass for the model's own.

    Args:
        state: Pipeline state with cv/job text, provider, model, api_key.

    Returns:
        State updates: competence score, experience score, global score, SSE event —
        or only the error when no score could be obtained.
    """
    # The messages are built directly rather than through ChatPromptTemplate:
    # from_messages() treats SystemMessage/HumanMessage instances as literal
    # messages, so a "{input}" placeholder would be sent to the LLM verbatim
    # instead of being replaced by the CV. Building them here also avoids
    # having to brace-escape CV text that may legitimately contain "{".
    messages = [
        SystemMessage(content=_SYSTEM_PROMPT),
        HumanMessage(content=_build_scorer_prompt(state["cv_text"], state["job_text"])),
    ]

    scores = None
    for attempt in range(1, LLM_ATTEMPTS + 1):
        call = state.get("trace", NO_TRACE).generation(
            "generate-scores",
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
                "Scorer LLM call failed — analysis stopped",
                exc_info=exc,
                extra={
                    "provider": state.get("provider"),
                    "model": state.get("model"),
                    "cause": cause,
                },
            )
            call.end(cause)
            return {"error": cause, "failed_step": "scoring"}

        scores = _read_scores(answer.text)
        call.end(
            OK if scores is not None else UNUSABLE_ANSWER,
            usage=usage_of(answer),
            answer=answer,
        )
        if scores is not None:
            break

        # The answer itself is not logged: it may quote the CV.
        logger.warning(
            "Scorer LLM answer without readable scores",
            extra={
                "provider": state.get("provider"),
                "model": state.get("model"),
                "attempt": attempt,
                "answer_length": len(answer.text),
            },
        )

    if scores is None:
        return {"error": UNUSABLE_ANSWER, "failed_step": "scoring"}

    score_competences, score_experience = scores
    score_global = compute_global_score(
        score_ats=state.get("score_ats", 0),
        score_competences=score_competences,
        score_experience=score_experience,
    )

    progress_event = {
        "type": "progress",
        "step": "scoring",
        "progress": 65,
        "data": {
            "score_global": score_global,
            "score_competences": score_competences,
            "score_experience": score_experience,
        },
    }

    logger.info(
        "Scorer node executed",
        extra={
            "score_global": score_global,
            "score_competences": score_competences,
            "score_experience": score_experience,
        },
    )

    return {
        "score_competences": score_competences,
        "score_experience": score_experience,
        "score_global": score_global,
        "stream_events": state.get("stream_events", []) + [progress_event],
    }
