"""Schemas of the dashboard statistics."""

import uuid
from datetime import date, datetime

from app.schemas.common import AppBaseModel


class SetupResponse(AppBaseModel):
    """What a new user has already done."""

    ai_configured: bool
    has_title: bool
    welcome_seen: bool
    has_cv: bool
    has_analysis: bool
    has_application: bool


class PeriodCount(AppBaseModel):
    """`start` is the Monday of the week, or the first day of the month."""

    start: date
    count: int


class DistributionItem(AppBaseModel):
    label: str
    count: int


class Distribution(AppBaseModel):
    """Most frequent first. `unknown` counts the offers without the information."""

    items: list[DistributionItem]
    unknown: int


class ApplicationStatsResponse(AppBaseModel):
    """
    `sent`, `interviews` and `accepted` are the steps reached, not the current
    column: a refused application that went through an interview counts in both.
    """

    total: int
    sent: int
    interviews: int
    accepted: int
    waiting: int
    rejected: int
    # The last one is the current period, still running.
    weekly: list[PeriodCount]
    monthly: list[PeriodCount]
    locations: Distribution
    platforms: Distribution
    contracts: Distribution


class ScoreSet(AppBaseModel):
    score_global: int
    ats: int
    competences: int
    experience: int


class ScorePoint(ScoreSet):
    id: uuid.UUID
    analysed_at: datetime
    # Unknown while the analysis is not attached to an application.
    company_name: str | None
    job_title: str | None


class ScoreTrend(AppBaseModel):
    """Mean global score of the first three analyses and of the last three."""

    first: int
    recent: int


class ScoreStatsResponse(AppBaseModel):
    count: int
    averages: ScoreSet | None
    trend: ScoreTrend | None
    # The latest ones, oldest first.
    points: list[ScorePoint]
