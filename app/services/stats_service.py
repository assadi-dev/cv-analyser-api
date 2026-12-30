"""Dashboard statistics use cases."""

import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.stats_repo import StatsRepository
from app.schemas.stats import ApplicationStatsResponse, ScoreStatsResponse, SetupResponse
from app.services.stats_calculator import compute_application_stats, compute_score_stats


class StatsService:
    def __init__(self, db: AsyncSession) -> None:
        self.stats_repo = StatsRepository(db)

    async def get_setup(self, user_id: uuid.UUID) -> SetupResponse:
        return SetupResponse.model_validate(await self.stats_repo.get_setup(user_id))

    async def get_applications(self, user_id: uuid.UUID, zone: ZoneInfo) -> ApplicationStatsResponse:
        return compute_application_stats(
            await self.stats_repo.list_applications(user_id),
            await self.stats_repo.list_status_events(user_id),
            now=datetime.now(timezone.utc),
            zone=zone,
        )

    async def get_scores(self, user_id: uuid.UUID) -> ScoreStatsResponse:
        return compute_score_stats(await self.stats_repo.list_completed_analyses(user_id))
