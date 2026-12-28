"""
Integration tests for the candidature / kanban status synchronisation.

`status` is deliberately stored twice — on `candidatures.status` and on
`kanban.status` — as accepted debt for the POC phase (see the note on
app/models/kanban.py). These tests are what keeps that duplication honest:
they walk every write path and assert the two columns never drift apart.

If someone later adds a fourth way to write a status, the parametrised test
at the bottom is the one that should start failing.
"""

import uuid

import pytest
from sqlalchemy import select

from app.models.candidature import Candidature
from app.models.kanban import Kanban
from app.repositories.kanban_repo import KanbanRepository
from app.schemas.candidature import (
    CandidatureCreate,
    CandidatureMove,
    CandidatureUpdate,
)
from app.services.candidature_services import CandidatureService


def new_payload(name: str = "Acme", status: str = "to_send") -> CandidatureCreate:
    return CandidatureCreate(company_name=name, job_title="dev", job_description="Offre de test", status=status)


async def entry_of(session, candidature_id) -> Kanban | None:
    result = await session.execute(
        select(Kanban).where(Kanban.candidature_id == candidature_id)
    )
    return result.scalar_one_or_none()


async def statuses(session, candidature_id) -> tuple[str, str | None]:
    """(candidatures.status, kanban.status) — the pair that must never diverge."""
    candidature = await session.get(Candidature, candidature_id)
    entry = await entry_of(session, candidature_id)
    return candidature.status, (entry.status if entry else None)


class TestCreation:
    """A candidature must never exist without its board entry."""

    async def test_creates_the_board_entry(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)
        entry = await entry_of(db_session, created.id)
        assert entry is not None
        assert entry.user_id == test_user.id

    async def test_entry_mirrors_the_initial_status(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(
            new_payload(status="interview"), test_user.id
        )
        assert await statuses(db_session, created.id) == ("interview", "interview")

    async def test_new_card_lands_at_the_end_of_its_column(self, db_session, test_user):
        service = CandidatureService(db_session)
        first = await service.create_candidature(new_payload("A", "sent"), test_user.id)
        second = await service.create_candidature(new_payload("B", "sent"), test_user.id)
        assert (await entry_of(db_session, first.id)).position == 0
        assert (await entry_of(db_session, second.id)).position == 1


class TestStatusEndpoint:
    """PATCH /{id}/status — the select on the list view."""

    async def test_syncs_both_columns(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)
        await service.set_status_candidature(created.id, test_user.id, "sent")
        assert await statuses(db_session, created.id) == ("sent", "sent")

    async def test_card_lands_at_the_end_of_the_target_column(self, db_session, test_user):
        service = CandidatureService(db_session)
        await service.create_candidature(new_payload("X", "sent"), test_user.id)
        moved = await service.create_candidature(new_payload("A", "to_send"), test_user.id)
        await service.set_status_candidature(moved.id, test_user.id, "sent")
        assert (await entry_of(db_session, moved.id)).position == 1

    async def test_unknown_candidature_raises(self, db_session, test_user):
        from app.core.exceptions import NotFoundError

        service = CandidatureService(db_session)
        with pytest.raises(NotFoundError):
            await service.set_status_candidature(uuid.uuid4(), test_user.id, "sent")

    async def test_another_users_candidature_raises(self, db_session, test_user, other_user):
        from app.core.exceptions import NotFoundError

        service = CandidatureService(db_session)
        theirs = await service.create_candidature(new_payload(), other_user.id)
        with pytest.raises(NotFoundError):
            await service.set_status_candidature(theirs.id, test_user.id, "sent")


class TestGenericUpdate:
    """
    PATCH /{id} — the forgotten write path.

    CandidatureUpdate carries an optional `status`, and this endpoint reads as
    unrelated to the board. It is the most likely place for the two columns to
    silently drift apart.
    """

    async def test_status_in_a_generic_update_syncs_the_board(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)
        await service.update_user_candidature(
            created.id, CandidatureUpdate(status="rejected"), test_user.id
        )
        assert await statuses(db_session, created.id) == ("rejected", "rejected")

    async def test_update_without_status_leaves_the_board_alone(self, db_session, test_user):
        """Editing notes must not move the card."""
        service = CandidatureService(db_session)
        await service.create_candidature(new_payload("X", "to_send"), test_user.id)
        created = await service.create_candidature(new_payload("A", "to_send"), test_user.id)
        before = (await entry_of(db_session, created.id)).position

        await service.update_user_candidature(
            created.id, CandidatureUpdate(notes="edited"), test_user.id
        )
        assert (await entry_of(db_session, created.id)).position == before
        assert await statuses(db_session, created.id) == ("to_send", "to_send")


class TestMove:
    """PATCH /{id}/move — drag & drop."""

    async def test_mirrors_status_onto_the_candidature(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)
        await service.move_candidature(
            created.id, test_user.id, CandidatureMove(status="interview")
        )
        assert await statuses(db_session, created.id) == ("interview", "interview")

    async def test_returns_the_applied_placement(self, db_session, test_user):
        service = CandidatureService(db_session)
        first = await service.create_candidature(new_payload("X", "sent"), test_user.id)
        created = await service.create_candidature(new_payload("A", "to_send"), test_user.id)

        result = await service.move_candidature(
            created.id, test_user.id,
            CandidatureMove(status="sent", before_id=None, after_id=first.id),
        )
        assert result.status == "sent"
        assert result.position == 0
        assert result.message == "candidature position has been updated"

    async def test_unknown_candidature_raises(self, db_session, test_user):
        from app.core.exceptions import NotFoundError

        service = CandidatureService(db_session)
        with pytest.raises(NotFoundError):
            await service.move_candidature(
                uuid.uuid4(), test_user.id, CandidatureMove(status="sent")
            )

    async def test_another_users_candidature_raises(self, db_session, test_user, other_user):
        from app.core.exceptions import NotFoundError

        service = CandidatureService(db_session)
        theirs = await service.create_candidature(new_payload(), other_user.id)
        with pytest.raises(NotFoundError):
            await service.move_candidature(
                theirs.id, test_user.id, CandidatureMove(status="sent")
            )


class TestDeletion:
    """Deleting a candidature must take its board entry with it."""

    async def test_cascade_removes_the_entry(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)
        assert await entry_of(db_session, created.id) is not None

        await service.delete_user_candidature(created.id, test_user.id)
        await db_session.flush()
        assert await entry_of(db_session, created.id) is None

    async def test_other_cards_keep_their_positions(self, db_session, test_user):
        """No recompaction: survivors keep the ranks they had."""
        service = CandidatureService(db_session)
        a = await service.create_candidature(new_payload("A", "sent"), test_user.id)
        b = await service.create_candidature(new_payload("B", "sent"), test_user.id)
        c = await service.create_candidature(new_payload("C", "sent"), test_user.id)

        await service.delete_user_candidature(b.id, test_user.id)
        await db_session.flush()
        assert (await entry_of(db_session, a.id)).position == 0
        assert (await entry_of(db_session, c.id)).position == 2


class TestMissingEntryRecovery:
    """
    A candidature with no board entry must not break an ordinary status change.

    Rows predating the kanban table, or a partial write, would otherwise turn
    a routine update into a 500.
    """

    async def test_status_change_recreates_a_missing_entry(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)
        entry = await entry_of(db_session, created.id)
        await db_session.delete(entry)
        await db_session.flush()
        assert await entry_of(db_session, created.id) is None

        await service.set_status_candidature(created.id, test_user.id, "sent")
        assert await statuses(db_session, created.id) == ("sent", "sent")

    async def test_move_recreates_a_missing_entry(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)
        await db_session.delete(await entry_of(db_session, created.id))
        await db_session.flush()

        result = await service.move_candidature(
            created.id, test_user.id, CandidatureMove(status="accepted")
        )
        assert result.status == "accepted"
        assert await statuses(db_session, created.id) == ("accepted", "accepted")


class TestNoWritePathDrifts:
    """
    The guard on the accepted debt.

    Every way of writing a status goes through here. A new write path that
    forgets to mirror the board makes this fail.
    """

    @pytest.mark.parametrize("path", ["status_endpoint", "generic_update", "move"])
    async def test_columns_stay_in_sync(self, db_session, test_user, path):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_payload(), test_user.id)

        if path == "status_endpoint":
            await service.set_status_candidature(created.id, test_user.id, "interview")
        elif path == "generic_update":
            await service.update_user_candidature(
                created.id, CandidatureUpdate(status="interview"), test_user.id
            )
        else:
            await service.move_candidature(
                created.id, test_user.id, CandidatureMove(status="interview")
            )

        candidature_status, board_status = await statuses(db_session, created.id)
        assert candidature_status == board_status == "interview"
