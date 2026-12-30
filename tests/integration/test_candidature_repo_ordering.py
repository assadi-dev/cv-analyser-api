"""
Integration tests for candidature list ordering.

`list_for_user` now orders by board position instead of creation date, so the
Kanban and the list view agree. The join is a LEFT OUTER on purpose: a
candidature without a board entry must still appear, sorted last.

This method also backs the paginated /candidatures page, so the filter and
the total count are covered here too — the ordering change must not disturb
either.
"""

from sqlalchemy import select

from app.models.candidature import Candidature
from app.models.kanban import Kanban
from app.repositories.candidature_repo import CandidatureRepository
from app.repositories.kanban_repo import KanbanRepository
from app.schemas.candidature import CandidatureCreate
from app.services.candidature_services import CandidatureService


async def add(service, name: str, status: str, user_id):
    return await service.create_candidature(
        CandidatureCreate(company_name=name, job_title="dev", job_description="Offre de test", status=status), user_id
    )


class TestOrdering:
    """Tests that the list follows the board."""

    async def test_orders_by_board_position(self, db_session, test_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)
        kanban = KanbanRepository(db_session)

        a = await add(service, "A", "sent", test_user.id)
        b = await add(service, "B", "sent", test_user.id)
        c = await add(service, "C", "sent", test_user.id)

        # Send C to the head of the column.
        entry = await kanban.get_by_candidature(test_user.id, c.id)
        await kanban.move(entry, "sent", before_id=None, after_id=a.id)

        items, _ = await repo.list_for_user(test_user.id, status="sent")
        assert [i.company_name for i in items] == ["C", "A", "B"]

    async def test_candidature_without_board_entry_sorts_last(self, db_session, test_user):
        """LEFT JOIN plus NULLS LAST: it must show up, not vanish."""
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)

        orphan = await add(service, "ORPHAN", "sent", test_user.id)
        entry = (await db_session.execute(
            select(Kanban).where(Kanban.candidature_id == orphan.id)
        )).scalar_one()
        await db_session.delete(entry)
        await db_session.flush()

        await add(service, "A", "sent", test_user.id)

        items, total = await repo.list_for_user(test_user.id, status="sent")
        names = [i.company_name for i in items]
        assert "ORPHAN" in names, "a candidature without a board entry disappeared"
        assert names[-1] == "ORPHAN"
        assert total == 2

    async def test_gaps_do_not_disturb_the_order(self, db_session, test_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)

        a = await add(service, "A", "sent", test_user.id)
        b = await add(service, "B", "sent", test_user.id)
        c = await add(service, "C", "sent", test_user.id)
        await service.delete_user_candidature(b.id, test_user.id)
        await db_session.flush()

        items, _ = await repo.list_for_user(test_user.id, status="sent")
        assert [i.company_name for i in items] == ["A", "C"]


class TestFilteringStillWorks:
    """The status filter still reads candidatures.status — unchanged by the join."""

    async def test_filters_by_status(self, db_session, test_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)
        await add(service, "A", "sent", test_user.id)
        await add(service, "B", "interview", test_user.id)

        items, total = await repo.list_for_user(test_user.id, status="interview")
        assert [i.company_name for i in items] == ["B"]
        assert total == 1

    async def test_without_filter_returns_every_column(self, db_session, test_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)
        await add(service, "A", "sent", test_user.id)
        await add(service, "B", "interview", test_user.id)

        items, total = await repo.list_for_user(test_user.id)
        assert total == 2
        assert {i.company_name for i in items} == {"A", "B"}

    async def test_scoped_to_the_owner(self, db_session, test_user, other_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)
        await add(service, "MINE", "sent", test_user.id)
        await add(service, "THEIRS", "sent", other_user.id)

        items, total = await repo.list_for_user(test_user.id)
        assert [i.company_name for i in items] == ["MINE"]
        assert total == 1


class TestPagination:
    """The join must not duplicate rows or break the count."""

    async def test_limit_and_offset(self, db_session, test_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)
        for name in ["A", "B", "C", "D"]:
            await add(service, name, "sent", test_user.id)

        first, total = await repo.list_for_user(test_user.id, limit=2, offset=0)
        second, _ = await repo.list_for_user(test_user.id, limit=2, offset=2)
        assert [i.company_name for i in first] == ["A", "B"]
        assert [i.company_name for i in second] == ["C", "D"]
        assert total == 4

    async def test_count_ignores_pagination(self, db_session, test_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)
        for name in ["A", "B", "C"]:
            await add(service, name, "sent", test_user.id)

        items, total = await repo.list_for_user(test_user.id, limit=1)
        assert len(items) == 1
        assert total == 3

    async def test_one_to_one_join_does_not_duplicate(self, db_session, test_user):
        service = CandidatureService(db_session)
        repo = CandidatureRepository(db_session)
        await add(service, "A", "sent", test_user.id)

        items, total = await repo.list_for_user(test_user.id)
        assert len(items) == 1
        assert total == 1
