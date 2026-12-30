"""
Analyses router — AI analysis with SSE streaming.
"""

from app.models.candidature import Candidature
from app.schemas.analyse import AnalyseRequestTemporary
from app.services.analyse_service import AnalyseService
from app.services.cv_service import CVService
import asyncio
import json
import uuid

from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.core.exceptions import (
    ConflictError,
    CVTextUnreadableError,
    InternalError,
    NotFoundError,
    UnprocessableError,
)
from app.core.logging import get_logger
from app.models.analyse import AnalyseStatus
from app.repositories.analyse_repo import AnalyseRepository
from app.repositories.candidature_repo import CandidatureRepository
from app.schemas.analyse import AnalyseRequest, AnalyseResponse, AnalyseStopResponse
from app.services import run_registry

logger = get_logger(__name__)
router = APIRouter(prefix="/analyses", tags=["Analyses"])


@router.get(
    "/{analyse_id}",
    response_model=AnalyseResponse,
    summary="Get a stored analysis result",
)
async def get_analyse(
    analyse_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> AnalyseResponse:
    repo = AnalyseRepository(db)
    analyse = await repo.get_by_user_and_id(uuid.UUID(user_id), analyse_id)
    if analyse is None:
        raise NotFoundError(resource="Analyse", resource_id=str(analyse_id))
    return AnalyseResponse.model_validate(analyse)





# Sentinel pushed on the queue once the producer task is over. An explicit
# end-of-stream marker is what lets the consumer drain everything already
# queued: polling Task.done() instead would stop the loop while the last
# events are still sitting in the queue.
_STREAM_END = run_registry.END


async def analyse_temporary_task(
    queue: asyncio.Queue,
    db: AsyncSession,
    user_id: uuid.UUID,
    request: AnalyseRequestTemporary,
    candidature: Candidature | None = None,
    cv_id: uuid.UUID | None = None,
) -> None:
    """
    Runs the analysis pipeline and pushes each SSE frame onto the queue.

    With a `candidature`, the analysis is recorded on it (and replaces the one
    it pointed at before). Without, it stays standalone. `cv_id` is the stored
    CV the text came from, recorded on the analysis in both cases.
    """
    service = AnalyseService(db)
    try:
        if candidature is None:
            events = service.run_stream_anonymous(user_id=user_id, request=request, cv_id=cv_id)
        else:
            events = service.run_stream_candidature(
                user_id=user_id,
                candidature=candidature,
                request=AnalyseRequest(
                    candidature_id=candidature.id,
                    cv_id=cv_id,
                    analyse_id=request.analyse_id,
                    cv_text=request.cv_text,
                    job_description=request.job_description,
                ),
            )
        async for event in events:
            # ensure_ascii=False : sinon json.dumps échappe les accents des
            # recommandations en séquences \uXXXX dans les frames SSE.
            await queue.put(f"data: {json.dumps(event, ensure_ascii=False)}\n\n")
    except asyncio.CancelledError:
        # The session is left as the cancellation found it: nothing of it may be
        # committed once the response ends.
        if db is not None:
            await db.rollback()
        raise
    except Exception as exc:
        logger.error(
            "SSE stream error",
            exc_info=exc,
            extra={"user_id": user_id},
        )
        error_event = {
            "type": "error",
            "message": "Analysis failed. Please try again.",
            "error_code": "ANALYSIS_FAILED",
        }
        await queue.put(f"data: {json.dumps(error_event)}\n\n")
    finally:
        # Always signal the end, including on error — otherwise the consumer
        # would wait on queue.get() forever.
        await queue.put(_STREAM_END)


@router.post(
    "/stream",
    response_class=StreamingResponse,
    summary="Start an AI analysis with SSE real-time streaming",
)
async def stream_analyse_temporary(
    job_description: Annotated[str, Form(min_length=10, description="Raw job offer text")],
    cv_file: Annotated[
        UploadFile | None,
        File(description="CV file to analyse — omit to use a stored CV through `cv_id`"),
    ] = None,
    cv_id: Annotated[
        uuid.UUID | None,
        Form(description="One of the user's stored CVs, used when no file is sent"),
    ] = None,
    candidature_id: Annotated[
        uuid.UUID | None,
        Form(description="Candidature to attach the analysis to — omit for a standalone one"),
    ] = None,
    analyse_id: Annotated[
        uuid.UUID | None,
        Form(description="Id to give the analysis, chosen by the client to follow or stop it"),
    ] = None,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """
    SSE streaming endpoint of an analysis, with or without a candidature.

    Expects multipart/form-data — `job_description` as a text field and
    `cv_file` as a file upload. Sending a JSON body yields a 422.

    The CV comes either from `cv_file` (read and thrown away, as before) or
    from `cv_id`, one of the user's stored CVs whose text was kept at upload.
    A file wins when both are sent.

    `candidature_id` is optional. When given, the user must own that
    candidature, and the resulting analysis is attached to it.

    `analyse_id` is optional: a UUID of the client's making, which the analysis
    takes as its own id and `POST /{analyse_id}/stop` expects. One already
    taken is refused (409). A stopped analysis ends with a "cancelled" event.
    """
    if cv_file is None and cv_id is None:
        raise UnprocessableError(detail="Send a CV file, or the id of one of your CVs.")

    # Resolved before streaming starts: once the response is open, a 404 can no
    # longer be reported as a status code.
    candidature = None
    if candidature_id is not None:
        candidature = await CandidatureRepository(db).get_by_user_and_id(
            uuid.UUID(user_id), candidature_id
        )
        if candidature is None:
            raise NotFoundError(
                resource="Candidature", resource_id=str(candidature_id)
            )

    if analyse_id is not None and (
        run_registry.is_running(user_id, analyse_id)
        or await AnalyseRepository(db).get_by_id(analyse_id) is not None
    ):
        raise ConflictError(detail="An analysis already has this id.")

    cv_service = CVService(db)
    if cv_file is not None:
        try:
            cv_text = await cv_service.extract_cv_text(cv_file, user_id)
        except InternalError as exc:
            # A supported file that cannot be parsed (corrupted, protected):
            # the CV is at fault, not the server.
            raise CVTextUnreadableError(
                detail="The CV file could not be read.",
                context={"filename": cv_file.filename},
            ) from exc
        stored_cv_id = None
    else:
        # `cv_id` is not None here: the guard above rejected neither being sent.
        cv_text = await cv_service.resolve_text(uuid.UUID(user_id), cv_id)  # type: ignore[arg-type]
        stored_cv_id = cv_id
 

    if not cv_text or not cv_text.strip():
        raise CVTextUnreadableError(
            detail="No text could be extracted from the CV file.",
            context={"filename": cv_file.filename if cv_file else None, "cv_id": str(cv_id) if cv_id else None},
        )


    async def event_generator() -> AsyncGenerator[str, None]:
        try:
            analyse_request = AnalyseRequestTemporary(
                cv_text=cv_text,
                job_description=job_description,
                analyse_id=analyse_id,
            )

            def produce(queue: asyncio.Queue):
                return analyse_temporary_task(
                    queue, db, uuid.UUID(user_id), analyse_request, candidature, stored_cv_id
                )

            async for frame in run_registry.follow(user_id, analyse_id, produce):
                yield frame
        except asyncio.CancelledError:
            logger.info("Client déconnecté")
        except Exception as exc:
            logger.error(
                "SSE stream error",
                exc_info=exc,
                extra={"user_id": user_id},
            )
            error_event = {
                "type": "error",
                "message": "Analysis failed. Please try again.",
                "error_code": "ANALYSIS_FAILED",
            }
            yield f"data: {json.dumps(error_event)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable Nginx buffering
        },
    )


@router.post(
    "/{analyse_id}/stop",
    response_model=AnalyseStopResponse,
    summary="Stop an analysis in progress",
)
async def stop_analyse(
    analyse_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> AnalyseStopResponse:
    """
    Stops the analysis this user started with this id, wherever it is. The call
    to the AI service is dropped and the stream ends with a "cancelled" event.

    `cancelled` is False when it is too late: the result is kept, or being kept.
    A stop that comes before its analysis is remembered for a short while.
    """
    analyse = await AnalyseRepository(db).get_by_user_and_id(uuid.UUID(user_id), analyse_id)
    is_over = analyse is not None and analyse.status == AnalyseStatus.COMPLETED
    if is_over or not run_registry.stop(user_id, analyse_id):
        return AnalyseStopResponse(cancelled=False)
    return AnalyseStopResponse(cancelled=True, message=run_registry.CANCELLED_MESSAGE)
