"""Goal repository."""

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal
from app.repositories.base import BaseRepository


class GoalRepository(BaseRepository[Goal]):
    """Data access layer for goals, one per user."""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(Goal, db)

    async def get_for_user(self, user_id: uuid.UUID) -> Goal | None:
        result = await self.db.execute(select(Goal).where(Goal.user_id == user_id))
        return result.scalar_one_or_none()

    async def save(self, goal: Goal) -> Goal:
        """Inserts or updates. Flushes: the request commits."""
        self.db.add(goal)
        await self.db.flush()
        await self.db.refresh(goal)
        return goal

    async def delete_for_user(self, user_id: uuid.UUID) -> None:
        await self.db.execute(delete(Goal).where(Goal.user_id == user_id))
