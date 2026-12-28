"""Reads behind the dashboard. Only the columns the statistics need, never whole rows."""

import uuid
from collections.abc import Sequence

from sqlalchemy import Row, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.analyse import Analyse
from app.models.candidature import Candidature
from app.models.candidature_status_event import CandidatureStatusEvent
from app.models.cv import CV
from app.models.job_board import JobBoard
from app.models.preference import Preference
from app.models.user import User
from app.repositories.analyse_repo import IS_COMPLETE

class StatsRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_applications(self, user_id: uuid.UUID) -> Sequence[Row]:
        result = await self.db.execute(
            select(
                Candidature.id,
                Candidature.status,
                Candidature.created_at,
                Candidature.company_city,
                Candidature.company_region,
                JobBoard.name.label("job_board"),
                Candidature.contract_type,
            )
            .outerjoin(JobBoard, JobBoard.id == Candidature.job_board_id)
            .where(Candidature.user_id == user_id)
        )
        return result.all()

    async def list_status_events(self, user_id: uuid.UUID) -> Sequence[Row]:
        """Oldest first."""
        result = await self.db.execute(
            select(
                CandidatureStatusEvent.candidature_id,
                CandidatureStatusEvent.status,
                CandidatureStatusEvent.occurred_at,
            )
            .where(CandidatureStatusEvent.user_id == user_id)
            .order_by(CandidatureStatusEvent.occurred_at)
        )
        return result.all()

    async def list_completed_analyses(self, user_id: uuid.UUID) -> Sequence[Row]:
        """
        Oldest first. `offer` identifies the text analysed: adding a candidature
        copies its analysis, and the copy has the same one.
        """
        result = await self.db.execute(
            select(
                Analyse.id,
                Analyse.created_at,
                Analyse.score_global,
                Analyse.score_ats,
                Analyse.score_competences,
                Analyse.score_experience,
                func.md5(Analyse.job_description).label("offer"),
                func.md5(func.coalesce(Analyse.cv_text, "")).label("cv"),
                Candidature.company_name,
                Candidature.job_title,
            )
            .outerjoin(Candidature, Candidature.analyse_id == Analyse.id)
            .where(Analyse.user_id == user_id, IS_COMPLETE)
            .order_by(Analyse.created_at)
        )
        return result.all()

    async def get_setup(self, user_id: uuid.UUID) -> Row:
        result = await self.db.execute(
            select(
                exists().where(Preference.user_id == user_id, Preference.ai_configured).label("ai_configured"),
                exists()
                .where(User.id == user_id, User.professional_title != "")
                .label("has_title"),
                exists()
                .where(Preference.user_id == user_id, Preference.welcome_seen)
                .label("welcome_seen"),
                exists().where(CV.user_id == user_id).label("has_cv"),
                exists().where(Analyse.user_id == user_id, IS_COMPLETE).label("has_analysis"),
                exists().where(Candidature.user_id == user_id).label("has_application"),
            )
        )
        return result.one()
