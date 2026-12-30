"""Job boards router: the user's own list."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.schemas.common import DeleteResponse, PaginatedResponse
from app.schemas.job_board import JobBoardCreate, JobBoardResponse, JobBoardSort, JobBoardUpdate
from app.services.favorite_job_board_service import FavoriteJobBoardService
from app.services.job_board_service import JobBoardService

router = APIRouter(prefix="/job-boards", tags=["Job boards"])


@router.get(
    "/favorites",
    response_model=list[JobBoardResponse],
    summary="List user's favorite job boards",
)
async def list_favorite_job_boards(
    user_id: str = Depends(get_current_user_id), db: AsyncSession = Depends(get_db)
) -> list[JobBoardResponse]:
    boards = await FavoriteJobBoardService(db).list_for_user(uuid.UUID(user_id))
    return [JobBoardResponse.model_validate(board) for board in boards]


@router.get(
    "/search",
    response_model=PaginatedResponse[JobBoardResponse],
    summary="One page of the user's job boards, searched and sorted",
)
async def search_job_boards(
    q: str = Query(default="", max_length=100, description="Part of a name, whatever its case"),
    sort: JobBoardSort = Query(default="name", description="name: A to Z. created_at: latest first"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=4, ge=1, le=100),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[JobBoardResponse]:
    boards, total = await JobBoardService(db).search(
        uuid.UUID(user_id), text=q, sort=sort, offset=(page - 1) * page_size, limit=page_size
    )
    return PaginatedResponse.build(
        items=[JobBoardResponse.model_validate(board) for board in boards],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=JobBoardResponse, status_code=201, summary="Add a job board")
async def create_job_board(
    body: JobBoardCreate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> JobBoardResponse:
    board = await JobBoardService(db).create(uuid.UUID(user_id), body)
    return JobBoardResponse.model_validate(board)


@router.patch("/{job_board_id}", response_model=JobBoardResponse, summary="Change a job board")
async def update_job_board(
    job_board_id: uuid.UUID,
    body: JobBoardUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> JobBoardResponse:
    board = await JobBoardService(db).update(uuid.UUID(user_id), job_board_id, body)
    return JobBoardResponse.model_validate(board)


@router.delete("/{job_board_id}", response_model=DeleteResponse, summary="Delete a job board")
async def delete_job_board(
    job_board_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> DeleteResponse:
    await JobBoardService(db).delete(uuid.UUID(user_id), job_board_id)
    return DeleteResponse(id=job_board_id)


@router.put(
    "/{job_board_id}/favorite",
    response_model=JobBoardResponse,
    summary="Add a job board to the favorites",
)
async def add_favorite_job_board(
    job_board_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> JobBoardResponse:
    board = await FavoriteJobBoardService(db).add(uuid.UUID(user_id), job_board_id)
    return JobBoardResponse.model_validate(board)


@router.delete(
    "/{job_board_id}/favorite",
    response_model=JobBoardResponse,
    summary="Remove a job board from the favorites",
)
async def remove_favorite_job_board(
    job_board_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> JobBoardResponse:
    board = await FavoriteJobBoardService(db).remove(uuid.UUID(user_id), job_board_id)
    return JobBoardResponse.model_validate(board)
