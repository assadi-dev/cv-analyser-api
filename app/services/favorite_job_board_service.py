"""The job boards a user marked as favorites."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.models.job_board import JobBoard
from app.repositories.favorite_job_board_repo import FavoriteJobBoardRepository
from app.repositories.job_board_repo import JobBoardRepository


class FavoriteJobBoardService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = FavoriteJobBoardRepository(db)
        self.boards = JobBoardRepository(db)

    async def list_for_user(self, user_id: uuid.UUID) -> list[JobBoard]:
        return await self.repo.list_for_user(user_id)

    async def add(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> JobBoard:
        board = await self._get(user_id, job_board_id)
        await self.repo.add(user_id, board.id)
        await self.db.refresh(board)
        return board

    async def remove(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> JobBoard:
        board = await self._get(user_id, job_board_id)
        await self.repo.remove(user_id, board.id)
        await self.db.refresh(board)
        return board

    async def _get(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> JobBoard:
        """Only one's own board can be a favorite."""
        board = await self.boards.get_by_user_and_id(user_id, job_board_id)
        if board is None:
            raise NotFoundError(resource="JobBoard", resource_id=str(job_board_id))
        return board
