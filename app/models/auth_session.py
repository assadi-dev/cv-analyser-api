"""AuthSession ORM model."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class AuthSession(BaseModel):
    """A device someone is signed in on. Signing out deletes the row."""

    __tablename__ = "auth_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    client: Mapped[str] = mapped_column(
        String(50), nullable=False, comment="matchcv-web | matchcv-mobile"
    )
    refresh_token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="SHA-256 of the only refresh token still valid"
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    def __repr__(self) -> str:
        return f"<AuthSession user_id={self.user_id} client={self.client}>"
