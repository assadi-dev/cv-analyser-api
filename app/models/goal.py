"""Goal ORM model."""

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import BaseModel


class Goal(BaseModel):
    """What the user aims for: a pace, a score and, optionally, a deadline. One per user."""

    __tablename__ = "goals"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    applications_target: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="Applications to send per period"
    )
    period: Mapped[str] = mapped_column(String(10), nullable=False, comment="week | month")
    score_target: Mapped[int] = mapped_column(Integer, nullable=False, comment="Global score, 50-100")
    duration_months: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="1 | 2 | 3, or null without a deadline"
    )
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)

    def __repr__(self) -> str:
        return f"<Goal user_id={self.user_id} {self.applications_target}/{self.period}>"
