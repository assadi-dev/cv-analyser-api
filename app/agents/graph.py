"""
LangGraph analysis pipeline.

Defines the StateGraph with 4 sequential nodes:
  parse_documents → compute_ats → compute_score → generate_recommendations
"""

import inspect
from collections.abc import Callable

from langgraph.graph import END, START, StateGraph

from app.agents.nodes.ats import compute_ats_node
from app.agents.nodes.parser import parse_documents
from app.agents.nodes.recommender import generate_recommendations_node
from app.agents.nodes.scorer import compute_score_node
from app.agents.state import AnalyseState
from app.core.logging import get_logger
from app.core.tracing import FAILED, NO_TRACE, OK

logger = get_logger(__name__)


def _next_after_score(state: AnalyseState) -> str:
    """Stops when the AI service could not be used: the next node would only fail again."""
    return END if state.get("error") else "generate_recommendations"


def _step(name: str, node: Callable) -> Callable:
    """
    The node, followed as one step of the trace of the analysis.

    A node that is not async stays so: LangGraph runs it off the event loop.
    """
    if inspect.iscoroutinefunction(node):
        async def run(state: AnalyseState) -> dict:
            step = state.get("trace", NO_TRACE).step(name)
            try:
                result = await node({**state, "trace": step})
            except BaseException:
                step.end(FAILED)
                raise
            step.end(result.get("error") or OK)
            return result
    else:
        def run(state: AnalyseState) -> dict:
            step = state.get("trace", NO_TRACE).step(name)
            try:
                result = node({**state, "trace": step})
            except BaseException:
                step.end(FAILED)
                raise
            step.end(result.get("error") or OK)
            return result
    return run


def build_analyse_graph() -> StateGraph:
    """
    Builds and compiles the LangGraph analysis pipeline.

    Graph structure:
        START
          ↓
        parse_documents      — validates and normalizes text
          ↓
        compute_ats          — keyword extraction + ATS score
          ↓
        compute_score        — LLM semantic scoring
          ↓ (END when the AI service cannot be used)
        generate_recommendations  — LLM recommendation generation
          ↓
        END

    Returns:
        Compiled LangGraph StateGraph ready for execution.
    """
    graph = StateGraph(AnalyseState)

    # Register nodes
    # The steps are named as in the events sent to the application.
    graph.add_node("parse_documents", _step("parse-documents", parse_documents))
    graph.add_node("compute_ats", _step("compute-ats-score", compute_ats_node))
    graph.add_node("compute_score", _step("score-cv", compute_score_node))
    graph.add_node(
        "generate_recommendations", _step("recommend-improvements", generate_recommendations_node)
    )

    # Define edges (sequential pipeline)
    graph.add_edge(START, "parse_documents")
    graph.add_edge("parse_documents", "compute_ats")
    graph.add_edge("compute_ats", "compute_score")
    graph.add_conditional_edges(
        "compute_score", _next_after_score, ["generate_recommendations", END]
    )
    graph.add_edge("generate_recommendations", END)

    compiled = graph.compile()
    logger.info("LangGraph analysis pipeline compiled successfully")
    return compiled


# Singleton graph instance
analyse_graph = build_analyse_graph()
