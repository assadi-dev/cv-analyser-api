"""CandidatureStatusEvent ORM model."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class CandidatureStatusEvent(BaseModel):
    """
    One status taken by a candidature, and when.

    `candidatures.status` only holds the current one: when an application was
    sent, or whether a refused one went through an interview, is only known here.
    """

    __tablename__ = "candidature_status_events"

    candidature_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("candidatures.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(50), nullable=False)
    # Not `created_at`: the database's now() is the same for a whole transaction.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    def __repr__(self) -> str:
        return f"<CandidatureStatusEvent candidature={self.candidature_id} status={self.status}>"
