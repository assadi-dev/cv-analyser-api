"""
Integration tests for the Kanban board read model.

`GET /candidatures/kanban` returns `{status: [cards]}` already grouped and
ordered, so the client renders it as-is. These tests pin the two properties
that make that safe: every column is always present, and the order matches
what a move just applied.
"""

import uuid

from app.schemas.candidature import CandidatureCreate, CandidatureMove
from app.services.candidature_services import CandidatureService

ALL_COLUMNS = {"to_send", "sent", "interview", "rejected", "accepted"}


async def add(service, name: str, status: str, user_id):
    return await service.create_candidature(
        CandidatureCreate(company_name=name, job_title="dev", job_description="Offre de test", status=status), user_id
    )


def names(board, column: str) -> list[str]:
    return [c.company_name for c in board.columns[column]]


class TestShape:
    """Tests the contract the board component depends on."""

    async def test_every_column_is_present_when_empty(self, db_session, test_user):
        """
        A column that vanishes when its last card leaves would leave nowhere
        to drop a card back into.
        """
        service = CandidatureService(db_session)
        board = await service.get_board(test_user.id)
        assert set(board.columns) == ALL_COLUMNS
        assert all(cards == [] for cards in board.columns.values())

    async def test_cards_land_in_their_own_column(self, db_session, test_user):
        service = CandidatureService(db_session)
        await add(service, "A", "sent", test_user.id)
        await add(service, "B", "interview", test_user.id)

        board = await service.get_board(test_user.id)
        assert names(board, "sent") == ["A"]
        assert names(board, "interview") == ["B"]
        assert names(board, "rejected") == []

    async def test_column_emptied_by_a_move_stays_present(self, db_session, test_user):
        service = CandidatureService(db_session)
        card = await add(service, "A", "sent", test_user.id)
        await service.move_candidature(
            card.id, test_user.id, CandidatureMove(status="accepted")
        )
        board = await service.get_board(test_user.id)
        assert board.columns["sent"] == []
        assert names(board, "accepted") == ["A"]


class TestOrdering:
    """The board must agree with what a move just applied."""

    async def test_cards_follow_their_rank(self, db_session, test_user):
        service = CandidatureService(db_session)
        a = await add(service, "A", "sent", test_user.id)
        await add(service, "B", "sent", test_user.id)
        c = await add(service, "C", "sent", test_user.id)

        await service.move_candidature(
            c.id, test_user.id,
            CandidatureMove(status="sent", before_id=None, after_id=a.id),
        )
        board = await service.get_board(test_user.id)
        assert names(board, "sent") == ["C", "A", "B"]

    async def test_gaps_do_not_disturb_the_order(self, db_session, test_user):
        service = CandidatureService(db_session)
        await add(service, "A", "sent", test_user.id)
        b = await add(service, "B", "sent", test_user.id)
        await add(service, "C", "sent", test_user.id)
        await service.delete_user_candidature(b.id, test_user.id)
        await db_session.flush()

        board = await service.get_board(test_user.id)
        assert names(board, "sent") == ["A", "C"]


class TestResilience:
    """Edge cases that must not make a card disappear from the board."""

    async def test_candidature_without_board_entry_still_shows(self, db_session, test_user):
        """
        Falls back to candidatures.status via a LEFT JOIN. An INNER JOIN here
        would hide the card from the board with no way to get it back.
        """
        from sqlalchemy import select

        from app.models.kanban import Kanban

        service = CandidatureService(db_session)
        orphan = await add(service, "ORPHAN", "sent", test_user.id)
        entry = (await db_session.execute(
            select(Kanban).where(Kanban.candidature_id == orphan.id)
        )).scalar_one()
        await db_session.delete(entry)
        await db_session.flush()

        board = await service.get_board(test_user.id)
        assert "ORPHAN" in names(board, "sent")

    async def test_orphan_sorts_after_ranked_cards(self, db_session, test_user):
        from sqlalchemy import select

        from app.models.kanban import Kanban

        service = CandidatureService(db_session)
        orphan = await add(service, "ORPHAN", "sent", test_user.id)
        await db_session.delete((await db_session.execute(
            select(Kanban).where(Kanban.candidature_id == orphan.id)
        )).scalar_one())
        await db_session.flush()
        await add(service, "RANKED", "sent", test_user.id)

        board = await service.get_board(test_user.id)
        assert names(board, "sent")[-1] == "ORPHAN"


class TestOwnership:
    """A board only ever shows its owner's cards."""

    async def test_other_users_cards_are_absent(self, db_session, test_user, other_user):
        service = CandidatureService(db_session)
        await add(service, "MINE", "sent", test_user.id)
        await add(service, "THEIRS", "sent", other_user.id)

        board = await service.get_board(test_user.id)
        assert names(board, "sent") == ["MINE"]

    async def test_unknown_user_gets_an_empty_board(self, db_session):
        service = CandidatureService(db_session)
        board = await service.get_board(uuid.uuid4())
        assert set(board.columns) == ALL_COLUMNS
        assert all(cards == [] for cards in board.columns.values())


class TestRouting:
    """
    Guards where the board lives.

    It sits on its own `/kanban` prefix rather than under `/candidatures`.
    Beyond being its own resource, that placement removes the ordering trap:
    a literal `/candidatures/kanban` competes with
    `/candidatures/{candidature_id}`, which matches first when declared
    earlier and rejects "kanban" as a malformed UUID.
    """

    async def test_board_is_mounted_on_its_own_prefix(self):
        from app.main import app

        paths = [getattr(r, "path", "") for r in app.routes]
        assert "/api/v1/kanban" in paths

    async def test_board_no_longer_lives_under_candidatures(self):
        from app.main import app

        paths = [getattr(r, "path", "") for r in app.routes]
        assert "/api/v1/candidatures/kanban" not in paths, (
            "the board moved to /api/v1/kanban; a path under /candidatures "
            "would again compete with /candidatures/{candidature_id}"
        )

    async def test_moves_stay_on_the_candidature(self):
        """Reading the board is its own resource; moving a card is not."""
        from app.main import app

        paths = [getattr(r, "path", "") for r in app.routes]
        assert "/api/v1/candidatures/{candidature_id}/move" in paths
