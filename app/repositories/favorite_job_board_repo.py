"""Favorite job boards repository."""

import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.job_board import FavoriteJobBoard, JobBoard


class FavoriteJobBoardRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_for_user(self, user_id: uuid.UUID) -> list[JobBoard]:
        """The favorite boards only, by name."""
        result = await self.db.execute(
            select(JobBoard)
            .join(FavoriteJobBoard, FavoriteJobBoard.job_board_id == JobBoard.id)
            .where(FavoriteJobBoard.user_id == user_id, JobBoard.user_id == user_id)
            .order_by(func.lower(JobBoard.name))
        )
        return list(result.scalars().all())

    async def add(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> None:
        """Adding twice changes nothing."""
        await self.db.execute(
            insert(FavoriteJobBoard)
            .values(user_id=user_id, job_board_id=job_board_id)
            .on_conflict_do_nothing()
        )

    async def remove(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> None:
        await self.db.execute(
            delete(FavoriteJobBoard).where(
                FavoriteJobBoard.user_id == user_id, FavoriteJobBoard.job_board_id == job_board_id
            )
        )
