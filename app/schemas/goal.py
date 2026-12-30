"""Schemas of the user's goal."""

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import AppBaseModel

GoalPeriod = Literal["week", "month"]

MAX_APPLICATIONS: dict[str, int] = {"week": 50, "month": 200}


class GoalUpdate(AppBaseModel):
    """The whole goal: it replaces the previous one."""

    applications_target: int = Field(..., ge=1)
    period: GoalPeriod
    score_target: int = Field(..., ge=50, le=100)
    duration_months: Literal[1, 2, 3] | None = None

    @model_validator(mode="after")
    def check_applications_target(self) -> "GoalUpdate":
        limit = MAX_APPLICATIONS[self.period]
        if self.applications_target > limit:
            raise ValueError(f"applications_target must be at most {limit} per {self.period}")
        return self


class GoalResponse(AppBaseModel):
    applications_target: int
    period: GoalPeriod
    score_target: int
    duration_months: int | None
    deadline: date | None
