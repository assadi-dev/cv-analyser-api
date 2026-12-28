"""JobBoard ORM model: a site where the user finds job offers."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, exists, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.core.database import Base
from app.models.base import BaseModel


class JobBoard(BaseModel):
    """
    One entry of a user's own list. Each account has its copy, so renaming or
    deleting one never touches anybody else.
    """

    __tablename__ = "job_boards"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    logo: Mapped[str | None] = mapped_column(Text, nullable=True, comment="Web address of an image")


# "Indeed" and "indeed" are the same board.
Index("uq_job_boards_user_name", JobBoard.user_id, func.lower(JobBoard.name), unique=True)


class FavoriteJobBoard(Base):
    """
    The boards a user offers themselves when adding a candidature. A row is a
    favorite; taking it away leaves the board in the list.
    """

    __tablename__ = "favorite_job_boards"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    job_board_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("job_boards.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# Read with each board, never written: the rows above are the only record.
JobBoard.is_favorite = column_property(
    exists()
    .where(
        FavoriteJobBoard.job_board_id == JobBoard.id,
        FavoriteJobBoard.user_id == JobBoard.user_id,
    )
    .correlate_except(FavoriteJobBoard)
)
