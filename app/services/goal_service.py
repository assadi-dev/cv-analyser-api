"""Goal use cases."""

import calendar
import uuid
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal
from app.repositories.goal_repo import GoalRepository
from app.schemas.goal import GoalResponse, GoalUpdate


def add_months(day: date, months: int) -> date:
    """The same day some months later, or the last day of a shorter month."""
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


class GoalService:
    def __init__(self, db: AsyncSession) -> None:
        self.goal_repo = GoalRepository(db)

    async def get(self, user_id: uuid.UUID) -> GoalResponse | None:
        goal = await self.goal_repo.get_for_user(user_id)
        return GoalResponse.model_validate(goal) if goal else None

    async def save(self, user_id: uuid.UUID, inputs: GoalUpdate, *, today: date) -> GoalResponse:
        """
        Replaces the goal. The deadline only starts again from today when its
        duration changes or once it has passed: correcting the pace must not
        push it back.
        """
        goal = await self.goal_repo.get_for_user(user_id) or Goal(user_id=user_id)
        is_running = goal.deadline is not None and goal.deadline >= today
        if inputs.duration_months is None:
            goal.deadline = None
        elif inputs.duration_months != goal.duration_months or not is_running:
            goal.deadline = add_months(today, inputs.duration_months)

        goal.applications_target = inputs.applications_target
        goal.period = inputs.period
        goal.score_target = inputs.score_target
        goal.duration_months = inputs.duration_months
        return GoalResponse.model_validate(await self.goal_repo.save(goal))

    async def delete(self, user_id: uuid.UUID) -> None:
        await self.goal_repo.delete_for_user(user_id)
