"""Job board repository."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.job_boards import DEFAULT_JOB_BOARDS
from app.models.job_board import JobBoard
from app.repositories.base import BaseRepository


class JobBoardRepository(BaseRepository[JobBoard]):
    def __init__(self, db: AsyncSession) -> None:
        super().__init__(JobBoard, db)

    async def list_for_user(self, user_id: uuid.UUID) -> list[JobBoard]:
        """Favorites first, then by name."""
        result = await self.db.execute(
            select(JobBoard)
            .where(JobBoard.user_id == user_id)
            .order_by(JobBoard.is_favorite.desc(), func.lower(JobBoard.name))
        )
        return list(result.scalars().all())

    async def search(
        self, user_id: uuid.UUID, *, text: str, sort: str, offset: int, limit: int
    ) -> tuple[list[JobBoard], int]:
        """One page of the list: by name from A to Z, or the latest added first."""
        filters = [JobBoard.user_id == user_id]
        if text:
            # `autoescape`: a "%" typed by the user is a character, not a joker.
            filters.append(func.lower(JobBoard.name).contains(text.lower(), autoescape=True))
        by_name = [func.lower(JobBoard.name)]
        # The defaults share their date of creation: the name, then the id, keep the pages stable.
        order = [JobBoard.created_at.desc(), *by_name] if sort == "created_at" else by_name

        items = await self.db.execute(
            select(JobBoard).where(*filters).order_by(*order, JobBoard.id).offset(offset).limit(limit)
        )
        total = await self.db.execute(select(func.count()).select_from(JobBoard).where(*filters))
        return list(items.scalars().all()), total.scalar_one()

    async def get_by_user_and_id(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> JobBoard | None:
        result = await self.db.execute(
            select(JobBoard).where(JobBoard.id == job_board_id, JobBoard.user_id == user_id)
        )
        return result.scalar_one_or_none()

    def add_defaults(self, user_id: uuid.UUID) -> None:
        """For a new account. Written with it, by the caller's transaction."""
        self.db.add_all([JobBoard(user_id=user_id, name=name) for name in DEFAULT_JOB_BOARDS])
