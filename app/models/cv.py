"""CV ORM model."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.analyse import Analyse
    from app.models.candidature import Candidature
    from app.models.file import File
    from app.models.user import User


class CV(BaseModel):
    """A resume file uploaded by a user."""

    __tablename__ = "cvs"

    # -------------------------------------------------------------------------
    # Foreign key
    # -------------------------------------------------------------------------
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # -------------------------------------------------------------------------
    # The file
    # -------------------------------------------------------------------------
    name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="Display name of the CV file"
    )
    # One file, one CV.
    file_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("files.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False,
        comment="Whether this CV is pre-selected for new analyses"
    )

    # -------------------------------------------------------------------------
    # Content
    # -------------------------------------------------------------------------
    extracted_text: Mapped[str | None] = mapped_column(
        Text, nullable=True,
        comment="Plain text read from the file at upload; analyses use it instead of parsing the file again"
    )

    # -------------------------------------------------------------------------
    # Relationships
    # -------------------------------------------------------------------------
    user: Mapped["User"] = relationship("User", back_populates="cvs")
    # Always loaded: a CV is never shown without its file, and goes with it.
    file: Mapped["File"] = relationship(
        "File", lazy="joined", innerjoin=True, cascade="all, delete-orphan", single_parent=True
    )
    candidatures: Mapped[list["Candidature"]] = relationship(
        "Candidature", back_populates="cv"
    )
    analyses: Mapped[list["Analyse"]] = relationship(
        "Analyse", back_populates="cv"
    )

    # What the API says of the file, under the names it has always used.
    @property
    def key(self) -> str:
        return self.file.key

    @property
    def mime_type(self) -> str:
        return self.file.mime_type

    @property
    def file_size_kb(self) -> int:
        return self.file.size // 1024

    def __repr__(self) -> str:
        return f"<CV id={self.id} name={self.name}>"
