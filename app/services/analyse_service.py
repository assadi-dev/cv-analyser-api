"""
Analyse service — orchestrates the LangGraph pipeline with SSE streaming.

Bridges the HTTP layer (FastAPI route) and the AI agent (LangGraph graph).
"""

from app.schemas.analyse import AnalyseRequestTemporary
from app.core.config import settings
from app.repositories.preference_repo import PreferenceRepository
from app.models import Preference
import asyncio
import uuid
from collections.abc import AsyncGenerator
from typing import Any

from cryptography.fernet import InvalidToken
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import RESULTS, analyse_graph, pick
from app.core.exceptions import AIProviderError
from app.core.logging import get_logger
from app.core.tracing import OK, captures_content, start_trace
from app.models.analyse import Analyse, AnalyseStatus
from app.models.candidature import Candidature
from app.repositories.analyse_repo import AnalyseRepository
from app.repositories.user_repo import UserRepository
from app.schemas.analyse import AnalyseRequest
from app.services import run_registry
from app.services.provider_service import ProviderService
from app.services.reasoning_service import ReasoningService
from app.services.token_usage_service import TokenUsageTracker

logger = get_logger(__name__)


def _provider_error(cause: str, provider: str | None, step: str | None) -> dict[str, Any]:
    """The last SSE event of an analysis the AI service stopped."""
    return {
        "type": "error",
        "message": "The AI service could not be used.",
        "error_code": "AI_PROVIDER_ERROR",
        # An AIProviderTestError or "unusable_answer", for the client to word.
        "cause": cause,
        "provider": provider,
        "step": step,
    }


class AnalyseService:
    """Orchestrates AI analysis and persists results."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def run_stream_candidature(
        self,
        *,
        user_id: uuid.UUID,
        candidature: Candidature | None,
        request: AnalyseRequest,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Executes the LangGraph pipeline and yields SSE events.

        Flow:
        1. Create the Analyse row and run the graph (see _run)
        2. Persist the results, attach them to the candidature
        3. Yield final "done" event with analyse_id

        Args:
            user_id:      Authenticated user's UUID.
            candidature:  The candidature being analysed, or None for a
                          standalone analysis.
            request:      The offer and the CV text. The route read that text
                          and checked that the CV is the user's.

        Yields:
            SSE event dicts (progress, result, done, error), each carrying
            analyse_id.
        """
        async for event in self._run(
            user_id=user_id,
            cv_text=request.cv_text or "",
            cv_id=request.cv_id,
            job_description=request.job_description,
            candidature=candidature,
            analyse_id=request.analyse_id,
        ):
            yield event

    async def run_stream_anonymous(
        self, *, user_id: uuid.UUID, request: AnalyseRequestTemporary, cv_id: uuid.UUID | None = None
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Executes the LangGraph pipeline and yields SSE events.

        Flow:
        1. Create the Analyse row and run the graph (see _run)
        2. Persist the results
        3. Yield final "done" event with analyse_id

        Args:
            user_id:      Authenticated user's UUID.
            request:      Analysis request body.
            cv_id:        The stored CV the text came from, already checked as
                          the user's. None when a file was sent.

        Yields:
            SSE event dicts (progress, result, done, error).
        """
        if not request.cv_text:
            raise ValueError("CV text is required")

        async for event in self._run(
            user_id=user_id,
            cv_text=request.cv_text,
            cv_id=cv_id,
            job_description=request.job_description,
            analyse_id=request.analyse_id,
        ):
            yield event

    @staticmethod
    async def _shows_thinking(preference: Preference) -> bool:
        """
        Whether to ask for the thinking, to read it in the trace.

        For Ollama only: its thinking models think here anyway, and asking merely
        gives the text back. Elsewhere it would change the answer and its price.
        """
        if not captures_content() or preference.ai_provider != "ollama":
            return False
        return await ReasoningService().supports_reasoning(
            "ollama", preference.ai_model, preference.ai_base_url or ""
        )

    async def _run(
        self,
        *,
        user_id: uuid.UUID,
        cv_text: str,
        job_description: str,
        cv_id: uuid.UUID | None = None,
        candidature: Candidature | None = None,
        analyse_id: uuid.UUID | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Runs the pipeline and records its outcome, for both kinds of analysis.

        When the AI service cannot be used, nothing is kept: the last event is an
        "error" saying why and at which step, and the candidature stays on the
        analysis it had. An analysis interrupted on the way is kept as canceled.
        """
        preference = await PreferenceRepository(self.db).get_by_user_id(user_id)
        try:
            api_key = (
                ProviderService.decrypt_api_key(preference.ai_api_key_encrypted)
                if preference.ai_api_key_encrypted
                else ""
            )
        except InvalidToken:
            # Encrypted with a SECRET_KEY that has changed since: useless, like a refused key.
            yield _provider_error("key_rejected", preference.ai_provider, "scoring")
            return
        if missing := preference.missing_ai_setting:
            yield _provider_error(missing, preference.ai_provider, "scoring")
            return

        # Created before the pipeline so its id can travel with every SSE event,
        # and so the graph nodes can reach the row through state["analyse_id"].
        # Scores are filled in once the graph is done.
        analyse_repo = AnalyseRepository(self.db)
        analyse = await analyse_repo.create_analyse(
            user_id=user_id,
            cv_id=cv_id,
            job_description=job_description,
            cv_text=cv_text,
            ai_provider=preference.ai_provider,
            ai_model=preference.ai_model,
            analyse_id=analyse_id,
        )
        row_id = analyse.id
        analyse_id = str(row_id)

        try:
            await self.db.commit()

            initial_state = {
                "analyse_id": analyse_id,
                "cv_text": cv_text,
                "job_text": job_description,
                "provider": preference.ai_provider,
                "model": preference.ai_model,
                "api_key": api_key,
                "base_url": preference.ai_base_url or "",
                "language": preference.preferred_language,
                "recommendation_detail": preference.recommendation_detail,
                "job_keywords": [],
                "cv_keywords": [],
                "score_ats": 0,
                "score_competences": 0,
                "score_experience": 0,
                "score_global": 0,
                "keywords_found": [],
                "keywords_missing": [],
                "recommandations": [],
                "stream_events": [],
                "error": None,
                "failed_step": None,
            }

            logger.info(
                "Analysis pipeline started",
                extra={
                    "user_id": str(user_id),
                    "analyse_id": analyse_id,
                    "candidature_id": str(candidature.id) if candidature else None,
                    "provider": preference.ai_provider,
                    "model": preference.ai_model,
                },
            )

            final_state: dict[str, Any] = {}
            yielded_event_count = 0
            # Sums the tokens of every LLM call in the graph (scoring, recommendations).
            usage = TokenUsageTracker()
            trace = start_trace(
                "analyze-cv",
                key=analyse_id,
                provider=preference.ai_provider,
                model=preference.ai_model,
                input={"cv_text": cv_text, "job_text": job_description},
            )
            initial_state["trace"] = trace

            try:
                initial_state["reasoning"] = await self._shows_thinking(preference)
                async for step_output in analyse_graph.astream(initial_state, config=usage.config):
                    for updates in step_output.values():
                        # Each node accumulates all previous events + its own new ones.
                        # Slice from where we left off to yield only the new ones.
                        all_events: list[dict] = updates.get("stream_events", [])
                        for event in all_events[yielded_event_count:]:
                            yield {**event, "analyse_id": analyse_id}
                        yielded_event_count = max(yielded_event_count, len(all_events))
                        final_state.update(updates)
                trace.end(final_state.get("error") or OK, answer=pick(final_state, RESULTS))
            finally:
                # Only if nothing closed it: stopped, the client left, or a node raised.
                trace.end(run_registry.interruption())

            usage.log(
                logger,
                "analysis",
                provider=preference.ai_provider,
                model=preference.ai_model,
                analyse_id=analyse_id,
            )

            # From here the outcome is being recorded: too late to stop.
            run_registry.seal_current()

            if final_state.get("error"):
                # Only the empty row created above: there is no result to keep.
                await analyse_repo.delete(analyse)
                await self.db.commit()
                yield _provider_error(
                    final_state["error"], preference.ai_provider, final_state.get("failed_step")
                )
                return

            await analyse_repo.update_results(analyse, final_state=final_state)
            # The association is carried by the candidature, in that direction only.
            # It replaces the analysis the candidature pointed at, now that there is
            # one to replace it with.
            if candidature is not None:
                await analyse_repo.attach_to_candidature(analyse, candidature)
            await self.db.commit()

            logger.info(
                "Analysis completed and persisted",
                extra={
                    "analyse_id": analyse_id,
                    "score_global": analyse.score_global,
                    "score_ats": analyse.score_ats,
                },
            )

            yield {"type": "done", "analyse_id": analyse_id}
        except asyncio.CancelledError:
            # Stopped by the user, or nobody is listening any more.
            await self.db.rollback()
            await analyse_repo.cancel(row_id)
            await self.db.commit()
            raise
        except Exception:
            # A failure keeps nothing, and must not leave a row "running".
            try:
                await self.db.rollback()
                await self.db.execute(
                    delete(Analyse).where(
                        Analyse.id == row_id, Analyse.status == AnalyseStatus.RUNNING
                    )
                )
                await self.db.commit()
            except Exception as cleanup_error:
                logger.error("Failed analysis left behind", exc_info=cleanup_error)
            raise
