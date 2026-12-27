"""Stats router — the figures of the dashboard."""

import uuid
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user_id, get_user_zone
from app.schemas.stats import ApplicationStatsResponse, ScoreStatsResponse, SetupResponse
from app.services.stats_service import StatsService

router = APIRouter(prefix="/stats", tags=["Stats"])


@router.get("/setup", response_model=SetupResponse, summary="What a new user has already done")
async def get_setup(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> SetupResponse:
    return await StatsService(db).get_setup(uuid.UUID(user_id))


@router.get(
    "/applications",
    response_model=ApplicationStatsResponse,
    summary="Applications: totals, pace and distribution",
)
async def get_application_stats(
    user_id: str = Depends(get_current_user_id),
    zone: ZoneInfo = Depends(get_user_zone),
    db: AsyncSession = Depends(get_db),
) -> ApplicationStatsResponse:
    return await StatsService(db).get_applications(uuid.UUID(user_id), zone)


@router.get(
    "/scores",
    response_model=ScoreStatsResponse,
    summary="Scores of the analyses over time",
)
async def get_score_stats(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> ScoreStatsResponse:
    return await StatsService(db).get_scores(uuid.UUID(user_id))
