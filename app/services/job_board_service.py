"""The user's own list of job boards."""

import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DuplicateError, NotFoundError
from app.models.job_board import JobBoard
from app.repositories.job_board_repo import JobBoardRepository
from app.schemas.job_board import JobBoardCreate, JobBoardSort, JobBoardUpdate


class JobBoardService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = JobBoardRepository(db)

    async def list_for_user(self, user_id: uuid.UUID) -> list[JobBoard]:
        return await self.repo.list_for_user(user_id)

    async def search(
        self, user_id: uuid.UUID, *, text: str, sort: JobBoardSort, offset: int, limit: int
    ) -> tuple[list[JobBoard], int]:
        return await self.repo.search(user_id, text=text.strip(), sort=sort, offset=offset, limit=limit)

    async def create(self, user_id: uuid.UUID, inputs: JobBoardCreate) -> JobBoard:
        return await self._save(JobBoard(user_id=user_id, **inputs.model_dump()))

    async def update(self, user_id: uuid.UUID, job_board_id: uuid.UUID, inputs: JobBoardUpdate) -> JobBoard:
        board = await self._get(user_id, job_board_id)
        changes = inputs.model_dump(exclude_unset=True)
        for field in ("name", "is_favorite"):
            # Required columns: a null there means nothing.
            if changes.get(field) is None:
                changes.pop(field, None)
        try:
            async with self.db.begin_nested():
                for field, value in changes.items():
                    setattr(board, field, value)
        except IntegrityError as exc:
            raise DuplicateError(resource="JobBoard", field="name") from exc
        await self.db.refresh(board)
        return board

    async def delete(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> None:
        """Its candidatures stay, without a job board (ON DELETE SET NULL)."""
        await self.repo.delete(await self._get(user_id, job_board_id))

    async def _get(self, user_id: uuid.UUID, job_board_id: uuid.UUID) -> JobBoard:
        board = await self.repo.get_by_user_and_id(user_id, job_board_id)
        if board is None:
            raise NotFoundError(resource="JobBoard", resource_id=str(job_board_id))
        return board

    async def _save(self, board: JobBoard) -> JobBoard:
        try:
            async with self.db.begin_nested():
                self.db.add(board)
        except IntegrityError as exc:
            raise DuplicateError(resource="JobBoard", field="name") from exc
        await self.db.refresh(board)
        return board
