"""File ORM model."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.user import User


class File(BaseModel):
    """
    What is known of a stored file, whatever it is for.

    What it is for has its own table, such as `cvs`, pointing here.
    """

    __tablename__ = "files"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    original_name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="Name of the file as it was sent"
    )
    size: Mapped[int] = mapped_column(Integer, nullable=False, comment="In bytes")
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    extension: Mapped[str] = mapped_column(String(10), nullable=False)
    key: Mapped[str] = mapped_column(
        String(512), nullable=False, unique=True, comment="Path of the file in the storage"
    )

    # Tells the session to delete the files of an account before the account.
    user: Mapped["User"] = relationship("User")

    def __repr__(self) -> str:
        return f"<File id={self.id} key={self.key}>"
