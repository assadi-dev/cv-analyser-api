"""
Dashboard calculations: no database and no clock, so they can be tested alone.
"""

import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Protocol, get_args
from zoneinfo import ZoneInfo

from app.schemas.candidature import ContractType
from app.schemas.stats import (
    ApplicationStatsResponse,
    Distribution,
    DistributionItem,
    PeriodCount,
    ScorePoint,
    ScoreSet,
    ScoreStatsResponse,
    ScoreTrend,
)

WEEKS_SHOWN = 8
MONTHS_SHOWN = 3
POINTS_SHOWN = 12
TREND_SIZE = 3


# How far each status is: going back undoes what came after.
STAGES = {"to_send": 0, "sent": 1, "interview": 2, "rejected": 3, "accepted": 3}


class StatusEvent(Protocol):
    status: str
    occurred_at: datetime


@dataclass(frozen=True)
class Progress:
    """How far an application went. `sent_at` is None while it is still to be sent."""

    sent_at: datetime | None
    had_interview: bool


def read_progress(status: str, events: Sequence[StatusEvent], created_at: datetime) -> Progress:
    """
    Reads the history of an application, oldest event first.

    The current status has the last word: a card moved to a column by mistake
    and brought back must not stay counted there. Going back to an earlier
    stage erases the later ones, and "to_send" erases everything.
    """
    if status == "to_send":
        return Progress(sent_at=None, had_interview=False)

    run: list[StatusEvent] = []
    for event in events:
        stage = STAGES.get(event.status, 0)
        run = [past for past in run if STAGES.get(past.status, 0) <= stage]
        run = [*run, event] if stage else []

    had_interview = status in ("interview", "accepted") or (
        # A refusal says nothing of what came before: the history does.
        status == "rejected" and any(event.status == "interview" for event in run)
    )
    return Progress(sent_at=run[0].occurred_at if run else created_at, had_interview=had_interview)


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _month_start(day: date, months_back: int = 0) -> date:
    index = day.year * 12 + day.month - 1 - months_back
    return date(index // 12, index % 12 + 1, 1)


def _distribution(labels: Iterable[str | None], always: Sequence[str] = ()) -> Distribution:
    """Groups what only differs by its case or spaces, under the most frequent spelling."""
    spellings: dict[str, Counter[str]] = {label.casefold(): Counter({label: 0}) for label in always}
    unknown = 0
    for raw in labels:
        label = " ".join((raw or "").split())
        if not label:
            unknown += 1
            continue
        spellings.setdefault(label.casefold(), Counter())[label] += 1

    items = [
        DistributionItem(label=spelling.most_common(1)[0][0], count=spelling.total())
        for spelling in spellings.values()
    ]
    # `always` keeps its order among equals: sort() is stable.
    items.sort(key=lambda item: -item.count)
    return Distribution(items=items, unknown=unknown)


def compute_application_stats(
    applications: Sequence, events: Sequence, *, now: datetime, zone: ZoneInfo
) -> ApplicationStatsResponse:
    history: dict[uuid.UUID, list[StatusEvent]] = {}
    for event in events:
        history.setdefault(event.candidature_id, []).append(event)

    progress = [read_progress(a.status, history.get(a.id, []), a.created_at) for a in applications]
    sent_days = [p.sent_at.astimezone(zone).date() for p in progress if p.sent_at]
    today = now.astimezone(zone).date()

    by_week = Counter(_week_start(day) for day in sent_days)
    by_month = Counter(_month_start(day) for day in sent_days)
    weeks = [_week_start(today) - timedelta(weeks=back) for back in reversed(range(WEEKS_SHOWN))]
    months = [_month_start(today, back) for back in reversed(range(MONTHS_SHOWN))]
    statuses = Counter(a.status for a in applications)

    return ApplicationStatsResponse(
        total=len(applications),
        sent=len(sent_days),
        interviews=sum(p.had_interview for p in progress),
        accepted=statuses["accepted"],
        waiting=statuses["sent"],
        rejected=statuses["rejected"],
        weekly=[PeriodCount(start=start, count=by_week[start]) for start in weeks],
        monthly=[PeriodCount(start=start, count=by_month[start]) for start in months],
        locations=_distribution(a.company_city or a.company_region for a in applications),
        platforms=_distribution(a.source_platform for a in applications),
        contracts=_distribution((a.contract_type for a in applications), always=get_args(ContractType)),
    )


def _mean(values: Sequence[int]) -> int:
    return round(sum(values) / len(values))


def _without_copies(analyses: Sequence) -> list[ScorePoint]:
    """
    Adding a candidature copies the analysis it comes from: same offer, same CV,
    same scores. Counted once, at the date of the original, under the name of the
    company, which only the copy knows.
    """
    points: dict[tuple, ScorePoint] = {}
    for a in analyses:
        key = (a.offer, a.cv, a.score_global, a.score_ats, a.score_competences, a.score_experience)
        known = points.get(key)
        if known is None:
            points[key] = ScorePoint(
                id=a.id,
                analysed_at=a.created_at,
                company_name=a.company_name,
                job_title=a.job_title,
                score_global=a.score_global,
                ats=a.score_ats,
                competences=a.score_competences,
                experience=a.score_experience,
            )
        elif known.company_name is None:
            points[key] = known.model_copy(
                update={"company_name": a.company_name, "job_title": a.job_title}
            )
    return list(points.values())


def compute_score_stats(analyses: Sequence) -> ScoreStatsResponse:
    points = _without_copies(analyses)
    if not points:
        return ScoreStatsResponse(count=0, averages=None, trend=None, points=[])

    scores = [point.score_global for point in points]
    return ScoreStatsResponse(
        count=len(points),
        averages=ScoreSet(
            score_global=_mean(scores),
            ats=_mean([p.ats for p in points]),
            competences=_mean([p.competences for p in points]),
            experience=_mean([p.experience for p in points]),
        ),
        # Under twice the size, both ends would share analyses.
        trend=ScoreTrend(first=_mean(scores[:TREND_SIZE]), recent=_mean(scores[-TREND_SIZE:]))
        if len(points) >= 2 * TREND_SIZE
        else None,
        points=points[-POINTS_SHOWN:],
    )
