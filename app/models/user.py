"""
User ORM model.

Represents an authenticated user. The identity is managed by better-auth
on the Next.js side; FastAPI stores only the necessary profile data.
"""

import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.analyse import Analyse
    from app.models.candidature import Candidature
    from app.models.chat_conversation import ChatConversation
    from app.models.cv import CV
    from app.models.preference import Preference


# How long an account works before its address is confirmed.
_TIME_TO_CONFIRM = timedelta(days=7)


class User(BaseModel):
    """Application user profile."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
        index=True,
    )

    auth_provider: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="email",
        comment="How the account was created: email | google",
    )

    password: Mapped[str | None] = mapped_column(String(255), nullable=True)

    auth_provider_id: Mapped[str | None] = mapped_column(
        String(255),
        unique=True,
        nullable=True,
        comment="Id of the linked Google account; an account with a password may have one too",
    )

    # -------------------------------------------------------------------------
    # Profile
    # -------------------------------------------------------------------------
    first_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    professional_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    email_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="Set when a confirmed address is replaced: the time to confirm starts again",
    )

   
    # -------------------------------------------------------------------------
    # Relationships
    # -------------------------------------------------------------------------

    preferences: Mapped["Preference"] = relationship(
        "Preference", back_populates="user", cascade="all, delete-orphan"
    )
    cvs: Mapped[list["CV"]] = relationship(
        "CV", back_populates="user", cascade="all, delete-orphan"
    )
    candidatures: Mapped[list["Candidature"]] = relationship(
        "Candidature", back_populates="user", cascade="all, delete-orphan"
    )
    conversations: Mapped[list["ChatConversation"]] = relationship(
        "ChatConversation", back_populates="user", cascade="all, delete-orphan"
    )
    analyses: Mapped[list["Analyse"]] = relationship(
        "Analyse", back_populates="user", cascade="all, delete-orphan"
    )

    @property
    def confirm_email_by(self) -> datetime | None:
        """After that, the API waits for the address to be confirmed. None once it is."""
        since = self.email_changed_at or self.created_at
        return None if self.email_verified else since + _TIME_TO_CONFIRM

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email}>"
