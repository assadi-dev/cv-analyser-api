"""JobBoard ORM model: a site where the user finds job offers."""

import uuid

from sqlalchemy import Boolean, ForeignKey, Index, String, Text, false, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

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
    is_favorite: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(),
        comment="Listed first when a candidature is added",
    )


# "Indeed" and "indeed" are the same board.
Index("uq_job_boards_user_name", JobBoard.user_id, func.lower(JobBoard.name), unique=True)
