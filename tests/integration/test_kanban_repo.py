"""
Integration tests for KanbanRepository.

These exercise the placement algorithm against a real Postgres, because that
is where it lives: the shift is a single UPDATE, and the DEFERRABLE unique
constraint is what makes its intermediate states legal. Mocks would prove
nothing here.

Every test runs inside a transaction that is always rolled back — see the
`db_session` fixture in tests/conftest.py.
"""

import uuid

import pytest
from sqlalchemy import select

from app.models.candidature import Candidature
from app.models.kanban import Kanban
from app.repositories.kanban_repo import KanbanRepository


async def make_card(session, user, name: str, status: str) -> Candidature:
    """Creates a candidature and its board entry, appended to its column."""
    candidature = Candidature(
        user_id=user.id, company_name=name, job_title="dev", status=status
    )
    session.add(candidature)
    await session.flush()
    repo = KanbanRepository(session)
    await repo.create_entry(candidature.id, user.id, status)
    return candidature


async def column(session, user, status: str) -> list[str]:
    """Company names of a column, in board order."""
    rows = await session.execute(
        select(Candidature.company_name)
        .join(Kanban, Kanban.candidature_id == Candidature.id)
        .where(Kanban.user_id == user.id, Kanban.status == status)
        .order_by(Kanban.position)
    )
    return [r[0] for r in rows.all()]


class TestNextPosition:
    """Tests for where a new card lands."""

    async def test_empty_column_starts_at_zero(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        assert await repo.next_position(test_user.id, "sent") == 0

    async def test_appends_after_the_highest(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        for name in ["A", "B", "C"]:
            await make_card(db_session, test_user, name, "sent")
        assert await repo.next_position(test_user.id, "sent") == 3

    async def test_uses_max_not_count(self, db_session, test_user):
        """
        Positions have gaps. Counting rows would collide with an existing
        card; only max + 1 is safe.
        """
        repo = KanbanRepository(db_session)
        a = await make_card(db_session, test_user, "A", "sent")
        await make_card(db_session, test_user, "B", "sent")
        await db_session.delete(a)
        await db_session.flush()
        # One row left, but it sits at position 1 — count would return 1 too.
        assert await repo.next_position(test_user.id, "sent") == 2

    async def test_columns_are_independent(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        await make_card(db_session, test_user, "A", "sent")
        assert await repo.next_position(test_user.id, "interview") == 0

    async def test_users_are_independent(self, db_session, test_user, other_user):
        repo = KanbanRepository(db_session)
        await make_card(db_session, test_user, "A", "sent")
        assert await repo.next_position(other_user.id, "sent") == 0


class TestCreateEntry:
    """Tests for board entry creation."""

    async def test_appends_to_its_column(self, db_session, test_user):
        await make_card(db_session, test_user, "A", "sent")
        await make_card(db_session, test_user, "B", "sent")
        assert await column(db_session, test_user, "sent") == ["A", "B"]

    async def test_mirrors_the_requested_status(self, db_session, test_user):
        card = await make_card(db_session, test_user, "A", "interview")
        repo = KanbanRepository(db_session)
        entry = await repo.get_by_candidature(test_user.id, card.id)
        assert entry.status == "interview"
        assert entry.position == 0


class TestMoveWithinColumn:
    """Tests for reordering inside one column."""

    async def test_move_to_head(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B", "C"]}
        entry = await repo.get_by_candidature(test_user.id, cards["C"].id)
        await repo.move(entry, "sent", before_id=None, after_id=cards["A"].id)
        assert await column(db_session, test_user, "sent") == ["C", "A", "B"]

    async def test_move_upwards(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B", "C", "D"]}
        entry = await repo.get_by_candidature(test_user.id, cards["D"].id)
        await repo.move(entry, "sent", before_id=cards["A"].id, after_id=cards["B"].id)
        assert await column(db_session, test_user, "sent") == ["A", "D", "B", "C"]

    async def test_move_downwards_needs_no_offset_correction(self, db_session, test_user):
        """
        The classic Kanban off-by-one does not apply here.

        Because deletions and moves never recompact a column, the moved card
        leaves its own hole behind — the cards between old and new position do
        not shift, so no `target -= 1` adjustment is needed.
        """
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B", "C", "D"]}
        entry = await repo.get_by_candidature(test_user.id, cards["A"].id)
        await repo.move(entry, "sent", before_id=cards["D"].id, after_id=None)
        assert await column(db_session, test_user, "sent") == ["B", "C", "D", "A"]

    async def test_move_to_tail(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B", "C"]}
        entry = await repo.get_by_candidature(test_user.id, cards["B"].id)
        await repo.move(entry, "sent", before_id=cards["C"].id, after_id=None)
        assert await column(db_session, test_user, "sent") == ["A", "C", "B"]

    async def test_card_does_not_shift_itself(self, db_session, test_user):
        """The moved card is excluded from the shift, or it would push itself."""
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B"]}
        entry = await repo.get_by_candidature(test_user.id, cards["B"].id)
        await repo.move(entry, "sent", before_id=None, after_id=cards["A"].id)
        refreshed = await repo.get_by_candidature(test_user.id, cards["B"].id)
        a_entry = await repo.get_by_candidature(test_user.id, cards["A"].id)
        assert refreshed.position < a_entry.position
        assert await column(db_session, test_user, "sent") == ["B", "A"]


class TestMoveAcrossColumns:
    """Tests for moving a card to another column."""

    async def test_move_to_empty_column(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        card = await make_card(db_session, test_user, "A", "sent")
        entry = await repo.get_by_candidature(test_user.id, card.id)
        moved = await repo.move(entry, "interview", before_id=None, after_id=None)
        assert moved.status == "interview"
        assert moved.position == 0
        assert await column(db_session, test_user, "sent") == []
        assert await column(db_session, test_user, "interview") == ["A"]

    async def test_insert_between_two_cards(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        x = await make_card(db_session, test_user, "X", "interview")
        y = await make_card(db_session, test_user, "Y", "interview")
        card = await make_card(db_session, test_user, "A", "sent")
        entry = await repo.get_by_candidature(test_user.id, card.id)
        await repo.move(entry, "interview", before_id=x.id, after_id=y.id)
        assert await column(db_session, test_user, "interview") == ["X", "A", "Y"]

    async def test_source_column_keeps_its_hole(self, db_session, test_user):
        """Leaving the column never triggers a recompaction of what remains."""
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B", "C"]}
        entry = await repo.get_by_candidature(test_user.id, cards["B"].id)
        await repo.move(entry, "interview", before_id=None, after_id=None)
        remaining = await repo.get_by_candidature(test_user.id, cards["C"].id)
        assert remaining.position == 2  # unchanged, gap left at 1
        assert await column(db_session, test_user, "sent") == ["A", "C"]


class TestMoveWithGaps:
    """Tests that holes in the numbering stay harmless."""

    async def test_insert_into_a_gapped_column(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B", "C"]}
        await db_session.delete(cards["B"])
        await db_session.flush()
        assert await column(db_session, test_user, "sent") == ["A", "C"]

        card = await make_card(db_session, test_user, "Z", "interview")
        entry = await repo.get_by_candidature(test_user.id, card.id)
        await repo.move(entry, "sent", before_id=cards["A"].id, after_id=cards["C"].id)
        assert await column(db_session, test_user, "sent") == ["A", "Z", "C"]


class TestMoveWithInvalidNeighbours:
    """
    Tests the fallback on unusable anchors.

    A neighbour that is not in the target column usually means a stale client
    cache, not an attack: the card falls back to the end of the column rather
    than failing the drag.
    """

    async def test_neighbour_from_another_column_is_ignored(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        elsewhere = await make_card(db_session, test_user, "X", "rejected")
        await make_card(db_session, test_user, "A", "sent")
        card = await make_card(db_session, test_user, "B", "interview")
        entry = await repo.get_by_candidature(test_user.id, card.id)
        await repo.move(entry, "sent", before_id=None, after_id=elsewhere.id)
        assert await column(db_session, test_user, "sent") == ["A", "B"]

    async def test_neighbour_from_another_user_is_invisible(self, db_session, test_user, other_user):
        """Ownership is enforced on the anchor lookup, not just on the card."""
        repo = KanbanRepository(db_session)
        theirs = await make_card(db_session, other_user, "THEIRS", "sent")
        await make_card(db_session, test_user, "A", "sent")
        card = await make_card(db_session, test_user, "B", "interview")
        entry = await repo.get_by_candidature(test_user.id, card.id)
        await repo.move(entry, "sent", before_id=None, after_id=theirs.id)
        # Appended to the end of *this* user's column, other user untouched.
        assert await column(db_session, test_user, "sent") == ["A", "B"]
        assert await column(db_session, other_user, "sent") == ["THEIRS"]

    async def test_unknown_neighbour_id_is_ignored(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        await make_card(db_session, test_user, "A", "sent")
        card = await make_card(db_session, test_user, "B", "interview")
        entry = await repo.get_by_candidature(test_user.id, card.id)
        await repo.move(entry, "sent", before_id=None, after_id=uuid.uuid4())
        assert await column(db_session, test_user, "sent") == ["A", "B"]


class TestSetStatus:
    """Tests for status changes coming from outside the board."""

    async def test_lands_at_the_end_of_the_target_column(self, db_session, test_user):
        repo = KanbanRepository(db_session)
        await make_card(db_session, test_user, "X", "interview")
        card = await make_card(db_session, test_user, "A", "sent")
        entry = await repo.get_by_candidature(test_user.id, card.id)
        await repo.set_status(entry, "interview")
        assert await column(db_session, test_user, "interview") == ["X", "A"]

    async def test_same_status_keeps_the_rank(self, db_session, test_user):
        """A no-op change must not quietly send the card to the bottom."""
        repo = KanbanRepository(db_session)
        cards = {n: await make_card(db_session, test_user, n, "sent")
                 for n in ["A", "B", "C"]}
        entry = await repo.get_by_candidature(test_user.id, cards["A"].id)
        await repo.set_status(entry, "sent")
        assert entry.position == 0
        assert await column(db_session, test_user, "sent") == ["A", "B", "C"]


class TestOwnership:
    """Tests that board reads never cross users."""

    async def test_get_by_candidature_is_scoped(self, db_session, test_user, other_user):
        repo = KanbanRepository(db_session)
        theirs = await make_card(db_session, other_user, "THEIRS", "sent")
        assert await repo.get_by_candidature(test_user.id, theirs.id) is None
        assert await repo.get_by_candidature(other_user.id, theirs.id) is not None
