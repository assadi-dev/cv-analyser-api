"""The user's list of job boards, and how candidatures point at it."""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.core.exceptions import DuplicateError, NotFoundError
from app.core.job_boards import DEFAULT_JOB_BOARDS
from app.models.candidature import Candidature
from app.repositories.job_board_repo import JobBoardRepository
from app.schemas.candidature import CandidatureCreate, CandidatureUpdate
from app.schemas.job_board import JobBoardCreate, JobBoardUpdate
from app.services.candidature_services import CandidatureService
from app.services.favorite_job_board_service import FavoriteJobBoardService
from app.services.job_board_service import JobBoardService


def offer(**fields) -> CandidatureCreate:
    return CandidatureCreate(company_name="Acme", job_title="dev", job_description="Offre", **fields)


async def names_in_list(db_session, user_id) -> list[str]:
    boards, _ = await JobBoardService(db_session).search(user_id, text="", sort="name", offset=0, limit=100)
    return [board.name for board in boards]


async def test_a_new_list_holds_the_defaults(db_session, test_user):
    JobBoardRepository(db_session).add_defaults(test_user.id)
    await db_session.flush()

    assert sorted(await names_in_list(db_session, test_user.id)) == sorted(DEFAULT_JOB_BOARDS)
    assert await FavoriteJobBoardService(db_session).list_for_user(test_user.id) == []


async def test_add_and_change(db_session, test_user):
    service = JobBoardService(db_session)
    board = await service.create(test_user.id, JobBoardCreate(name="  Zety  ", description="CV", logo=""))
    assert (board.name, board.description, board.logo, board.is_favorite) == ("Zety", "CV", None, False)

    changed = await service.update(test_user.id, board.id, JobBoardUpdate(name=None, description=None))
    assert (changed.name, changed.description) == ("Zety", None)


async def test_only_the_favorites_are_listed(db_session, test_user):
    boards = JobBoardService(db_session)
    favorites = FavoriteJobBoardService(db_session)
    zety = await boards.create(test_user.id, JobBoardCreate(name="Zety"))
    apec = await boards.create(test_user.id, JobBoardCreate(name="apec"))
    await boards.create(test_user.id, JobBoardCreate(name="Indeed"))

    assert (await favorites.add(test_user.id, zety.id)).is_favorite is True
    await favorites.add(test_user.id, zety.id)  # Twice is once.
    await favorites.add(test_user.id, apec.id)
    assert [(b.name, b.is_favorite) for b in await favorites.list_for_user(test_user.id)] == [
        ("apec", True),
        ("Zety", True),
    ]

    assert (await favorites.remove(test_user.id, apec.id)).is_favorite is False
    assert [b.name for b in await favorites.list_for_user(test_user.id)] == ["Zety"]
    assert len(await names_in_list(db_session, test_user.id)) == 3

    await boards.delete(test_user.id, zety.id)
    assert await favorites.list_for_user(test_user.id) == []


async def test_two_boards_cannot_share_a_name(db_session, test_user):
    service = JobBoardService(db_session)
    await service.create(test_user.id, JobBoardCreate(name="Apec"))
    other = await service.create(test_user.id, JobBoardCreate(name="Indeed"))

    with pytest.raises(DuplicateError):
        await service.create(test_user.id, JobBoardCreate(name="APEC"))
    with pytest.raises(DuplicateError):
        await service.update(test_user.id, other.id, JobBoardUpdate(name="apec"))


def test_a_logo_is_a_web_address():
    with pytest.raises(ValidationError):
        JobBoardCreate(name="Apec", logo="javascript:alert(1)")


async def test_nobody_reaches_the_board_of_another(db_session, test_user, other_user):
    service = JobBoardService(db_session)
    theirs = await service.create(other_user.id, JobBoardCreate(name="Apec"))
    candidatures = CandidatureService(db_session)
    mine = await candidatures.create_candidature(offer(), test_user.id)

    assert await names_in_list(db_session, test_user.id) == []
    with pytest.raises(NotFoundError):
        await FavoriteJobBoardService(db_session).add(test_user.id, theirs.id)
    with pytest.raises(NotFoundError):
        await FavoriteJobBoardService(db_session).remove(test_user.id, theirs.id)
    with pytest.raises(NotFoundError):
        await service.update(test_user.id, theirs.id, JobBoardUpdate(name="Mien"))
    with pytest.raises(NotFoundError):
        await service.delete(test_user.id, theirs.id)
    with pytest.raises(NotFoundError):
        await candidatures.create_candidature(offer(job_board_id=theirs.id), test_user.id)
    with pytest.raises(NotFoundError):
        await candidatures.update_user_candidature(mine.id, CandidatureUpdate(job_board_id=theirs.id), test_user.id)
    with pytest.raises(NotFoundError):
        await candidatures.create_candidature(offer(job_board_id=uuid.uuid4()), test_user.id)


async def test_deleting_a_board_keeps_its_candidatures(db_session, test_user):
    service = JobBoardService(db_session)
    board = await service.create(test_user.id, JobBoardCreate(name="Apec"))
    card = await CandidatureService(db_session).create_candidature(offer(job_board_id=board.id), test_user.id)

    await service.delete(test_user.id, board.id)

    kept = await db_session.get(Candidature, card.id, populate_existing=True)
    assert kept is not None and kept.job_board_id is None


async def test_every_read_of_a_candidature_brings_its_board(db_session, test_user):
    boards = JobBoardService(db_session)
    first = await boards.create(test_user.id, JobBoardCreate(name="Apec"))
    second = await boards.create(test_user.id, JobBoardCreate(name="Zety", logo="https://zety.test/logo.png"))
    service = CandidatureService(db_session)

    card = await service.create_candidature(offer(job_board_id=first.id), test_user.id)
    assert card.job_board.name == "Apec"

    changed = await service.update_user_candidature(card.id, CandidatureUpdate(job_board_id=second.id), test_user.id)
    assert (changed.job_board.name, changed.job_board.logo) == ("Zety", "https://zety.test/logo.png")

    board = await service.get_board(test_user.id)
    assert board.columns["to_send"][0].job_board.name == "Zety"

    cleared = await service.update_user_candidature(card.id, CandidatureUpdate(job_board_id=None), test_user.id)
    assert cleared.job_board is None


async def test_the_board_of_another_user_is_never_shown(db_session, test_user, other_user):
    theirs = await JobBoardService(db_session).create(other_user.id, JobBoardCreate(name="Apec"))
    card = await CandidatureService(db_session).create_candidature(offer(), test_user.id)
    # Written behind the service, which would refuse it.
    row = await db_session.get(Candidature, card.id)
    row.job_board_id = theirs.id
    await db_session.flush()
    await db_session.refresh(row)

    assert row.job_board is None


async def test_the_search_is_paged_sorted_and_scoped(db_session, test_user, other_user):
    service = JobBoardService(db_session)
    for name in ["delta", "Alpha", "charlie", "Bravo", "echo"]:
        await service.create(test_user.id, JobBoardCreate(name=name))
    await service.create(other_user.id, JobBoardCreate(name="Alien"))

    async def page(text="", sort="name", offset=0):
        boards, total = await service.search(test_user.id, text=text, sort=sort, offset=offset, limit=4)
        return [board.name for board in boards], total

    assert await page() == (["Alpha", "Bravo", "charlie", "delta"], 5)
    assert await page(offset=4) == (["echo"], 5)
    assert await page(text=" AL ") == (["Alpha"], 1)
    # A joker typed by the user is only a character.
    assert await page(text="%") == ([], 0)

    newest = (await service.search(test_user.id, text="echo", sort="name", offset=0, limit=1))[0][0]
    newest.created_at = datetime(2030, 1, 1, tzinfo=UTC)
    await db_session.flush()
    assert (await page(sort="created_at"))[0][0] == "echo"
