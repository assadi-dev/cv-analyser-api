"""
Analyse service — orchestrates the LangGraph pipeline with SSE streaming.

Bridges the HTTP layer (FastAPI route) and the AI agent (LangGraph graph).
"""

from app.schemas.analyse import AnalyseRequestTemporary
from app.core.config import settings
from app.repositories.preference_repo import PreferenceRepository
from app.models import Preference
import uuid
from collections.abc import AsyncGenerator
from typing import Any

from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import analyse_graph
from app.core.exceptions import AIProviderError
from app.core.logging import get_logger
from app.models.analyse import Analyse
from app.models.candidature import Candidature
from app.repositories.analyse_repo import AnalyseRepository
from app.repositories.cv_repo import CVRepository
from app.repositories.user_repo import UserRepository
from app.schemas.analyse import AnalyseRequest
from app.services.cv_parser_services import CVParserService
from app.services.provider_service import ProviderService
from app.services.token_usage_service import TokenUsageTracker

logger = get_logger(__name__)


def _provider_error(cause: str, provider: str | None, step: str | None) -> dict[str, Any]:
    """The last SSE event of an analysis the AI service stopped."""
    return {
        "type": "error",
        "message": "The AI service could not be used.",
        "error_code": "AI_PROVIDER_ERROR",
        # An AIProviderTestError, for the client to word.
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
        1. Resolve CV text (from request or stored file)
        2. Create the Analyse row and run the graph (see _run)
        3. Persist the results, attach them to the candidature
        4. Yield final "done" event with analyse_id

        Args:
            user_id:      Authenticated user's UUID.
            candidature:  The candidature being analysed, or None for a
                          standalone analysis.
            request:      Analysis request body.

        Yields:
            SSE event dicts (progress, result, done, error), each carrying
            analyse_id.
        """
        # ---------------------------------------------------------------
        # Step 1 — Resolve CV text
        # ---------------------------------------------------------------
        cv_text = request.cv_text

        if not cv_text and request.cv_id:
            cv_repo = CVRepository(self.db)
            cv = await cv_repo.get_by_id(request.cv_id)
            if cv:
                cv_text = CVParserService.parse_file(cv.file_path)

        if not cv_text:
            # Fall back to user's default CV
            cv_repo = CVRepository(self.db)
            default_cv = await cv_repo.get_default_for_user(user_id)
            if default_cv:
                cv_text = CVParserService.parse_file(default_cv.file_path)

        async for event in self._run(
            user_id=user_id,
            cv_text=cv_text or "",
            cv_id=request.cv_id,
            job_description=request.job_description,
            candidature=candidature,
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
        ):
            yield event

    async def _run(
        self,
        *,
        user_id: uuid.UUID,
        cv_text: str,
        job_description: str,
        cv_id: uuid.UUID | None = None,
        candidature: Candidature | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Runs the pipeline and records its outcome, for both kinds of analysis.

        When the AI service cannot be used, nothing is kept: the last event is an
        "error" saying why and at which step, and the candidature stays on the
        analysis it had.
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
        )
        await self.db.commit()
        analyse_id = str(analyse.id)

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

        async for step_output in analyse_graph.astream(initial_state, config=usage.config):
            for updates in step_output.values():
                # Each node accumulates all previous events + its own new ones.
                # Slice from where we left off to yield only the new ones.
                all_events: list[dict] = updates.get("stream_events", [])
                for event in all_events[yielded_event_count:]:
                    yield {**event, "analyse_id": analyse_id}
                yielded_event_count = max(yielded_event_count, len(all_events))
                final_state.update(updates)

        usage.log(
            logger,
            "analysis",
            provider=preference.ai_provider,
            model=preference.ai_model,
            analyse_id=analyse_id,
        )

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
