"""Goal router — the pace, score and deadline a user aims for."""

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user_id, get_user_zone
from app.schemas.goal import GoalResponse, GoalUpdate
from app.services.goal_service import GoalService

router = APIRouter(prefix="/goal", tags=["Goal"])


@router.get("", response_model=GoalResponse | None, summary="Get the goal, or null without one")
async def get_goal(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> GoalResponse | None:
    return await GoalService(db).get(uuid.UUID(user_id))


@router.put("", response_model=GoalResponse, summary="Set or replace the goal")
async def save_goal(
    body: GoalUpdate,
    user_id: str = Depends(get_current_user_id),
    zone: ZoneInfo = Depends(get_user_zone),
    db: AsyncSession = Depends(get_db),
) -> GoalResponse:
    return await GoalService(db).save(uuid.UUID(user_id), body, today=datetime.now(zone).date())


@router.delete("", status_code=status.HTTP_204_NO_CONTENT, summary="Remove the goal")
async def delete_goal(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await GoalService(db).delete(uuid.UUID(user_id))
