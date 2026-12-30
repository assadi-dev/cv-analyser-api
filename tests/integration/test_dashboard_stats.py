"""Integration tests of the status history, the statistics and the goal."""

from datetime import date
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select

from app.schemas.job_board import JobBoardCreate
from app.services.job_board_service import JobBoardService
from app.core.dependencies import get_user_zone
from app.core.exceptions import ValidationError
from app.models import CV, Analyse, CandidatureStatusEvent, Preference
from app.schemas.candidature import CandidatureCreate, CandidatureMove, CandidatureUpdate
from app.schemas.goal import GoalUpdate
from app.services.candidature_services import CandidatureService
from app.services.goal_service import GoalService, add_months
from app.services.preference_services import PreferenceService
from app.services.stats_service import StatsService

PARIS = ZoneInfo("Europe/Paris")


async def add(session, user, status="to_send", **fields):
    return await CandidatureService(session).create_candidature(
        CandidatureCreate(company_name="Acme", job_title="dev", job_description="Offre", status=status, **fields),
        user.id,
    )


async def history(session, candidature_id) -> list[str]:
    result = await session.execute(
        select(CandidatureStatusEvent.status)
        .where(CandidatureStatusEvent.candidature_id == candidature_id)
        .order_by(CandidatureStatusEvent.occurred_at)
    )
    return list(result.scalars())


class TestStatusHistory:
    async def test_every_way_of_changing_a_status_is_kept(self, db_session, test_user):
        service = CandidatureService(db_session)
        card = await add(db_session, test_user)
        await service.set_status_candidature(card.id, test_user.id, "sent")
        await service.move_candidature(card.id, test_user.id, CandidatureMove(status="interview"))
        await service.update_user_candidature(card.id, CandidatureUpdate(status="rejected"), test_user.id)
        await db_session.flush()
        assert await history(db_session, card.id) == ["to_send", "sent", "interview", "rejected"]

    async def test_what_is_not_a_change_is_not_kept(self, db_session, test_user):
        service = CandidatureService(db_session)
        card = await add(db_session, test_user, "sent")
        await service.set_status_candidature(card.id, test_user.id, "sent")
        await service.move_candidature(card.id, test_user.id, CandidatureMove(status="sent"))
        await service.update_user_candidature(card.id, CandidatureUpdate(status="sent", notes="x"), test_user.id)
        await db_session.flush()
        assert await history(db_session, card.id) == ["sent"]


class TestApplicationStats:
    async def test_counts_only_the_users(self, db_session, test_user, other_user):
        service = CandidatureService(db_session)
        board = await JobBoardService(db_session).create(test_user.id, JobBoardCreate(name="LinkedIn"))
        await add(db_session, test_user, company_city="Nantes", job_board_id=board.id)
        refused = await add(db_session, test_user, "interview")
        await service.set_status_candidature(refused.id, test_user.id, "rejected")
        await add(db_session, other_user, "accepted")
        await db_session.flush()

        stats = await StatsService(db_session).get_applications(test_user.id, PARIS)
        assert (stats.total, stats.sent, stats.interviews, stats.accepted, stats.rejected) == (2, 1, 1, 0, 1)
        assert stats.weekly[-1].count == 1
        assert stats.platforms.unknown == 1
        assert [item.label for item in stats.platforms.items] == ["LinkedIn"]


class TestScoresAndSetup:
    async def test_an_interrupted_analysis_is_not_a_zero(self, db_session, test_user):
        db_session.add(Analyse(user_id=test_user.id, job_description="Offre"))
        await db_session.flush()
        service = StatsService(db_session)
        assert (await service.get_scores(test_user.id)).count == 0
        assert not (await service.get_setup(test_user.id)).has_analysis

    async def test_the_copy_made_for_a_candidature_counts_once(self, db_session, test_user):
        analyse = Analyse(user_id=test_user.id, job_description="Offre", score_global=78, score_ats=70, status="completed")
        db_session.add(analyse)
        await db_session.flush()
        await add(db_session, test_user, analyse_id=analyse.id)

        scores = await StatsService(db_session).get_scores(test_user.id)
        assert scores.count == 1
        assert scores.points[0].company_name == "Acme"

    async def test_the_default_service_is_not_a_choice(self, db_session, test_user):
        db_session.add(Preference(user_id=test_user.id))
        db_session.add(CV(user_id=test_user.id, name="cv.pdf", key="cv.pdf"))
        await db_session.flush()
        service = StatsService(db_session)
        setup = await service.get_setup(test_user.id)
        assert (setup.ai_configured, setup.has_cv, setup.has_application) == (False, True, False)

        user_id = test_user.id
        # As in a request: the user is read from the database, not left over from the fixture.
        db_session.expunge(test_user)
        await PreferenceService(db_session).update_ai_provider(
            str(user_id),
            SimpleNamespace(ai_provider="ollama", ai_model="m", ai_base_url="http://localhost:11434", ai_api_key=None),
        )
        assert (await service.get_setup(user_id)).ai_configured


def goal(**fields) -> GoalUpdate:
    return GoalUpdate(**{"applications_target": 4, "period": "week", "score_target": 80, "duration_months": 2, **fields})


class TestGoal:
    async def test_set_change_and_remove(self, db_session, test_user, other_user):
        service = GoalService(db_session)
        assert await service.get(test_user.id) is None

        first = await service.save(test_user.id, goal(), today=date(2026, 12, 27))
        assert first.deadline == date(2027, 2, 27)
        assert await service.get(other_user.id) is None

        # Another pace, ten days later: the deadline stays.
        changed = await service.save(test_user.id, goal(applications_target=6), today=date(2027, 1, 6))
        assert (changed.applications_target, changed.deadline) == (6, date(2027, 2, 27))
        # Another duration, or a deadline already passed: it starts again.
        assert (await service.save(test_user.id, goal(duration_months=1), today=date(2027, 1, 6))).deadline == date(2027, 2, 6)
        assert (await service.save(test_user.id, goal(duration_months=1), today=date(2027, 3, 1))).deadline == date(2027, 4, 1)
        assert (await service.save(test_user.id, goal(duration_months=None), today=date(2027, 3, 1))).deadline is None

        await service.delete(test_user.id)
        assert await service.get(test_user.id) is None

    def test_a_short_month_ends_the_deadline_earlier(self):
        assert add_months(date(2026, 12, 31), 2) == date(2027, 2, 28)

    @pytest.mark.parametrize(
        "fields",
        [{"applications_target": 0}, {"applications_target": 51}, {"applications_target": 201, "period": "month"},
         {"score_target": 49}, {"score_target": 101}, {"duration_months": 4}],
    )
    def test_refuses_what_makes_no_sense(self, fields):
        with pytest.raises(PydanticValidationError):
            goal(**fields)

    def test_a_month_allows_more(self):
        assert goal(applications_target=200, period="month").applications_target == 200


class TestTimeZone:
    def test_known(self):
        assert get_user_zone("America/New_York").key == "America/New_York"

    @pytest.mark.parametrize("name", ["", "Mars/Olympus", "../../etc/passwd", "/etc/passwd", "Europe"])
    def test_unknown_is_refused(self, name):
        with pytest.raises(ValidationError):
            get_user_zone(name)
