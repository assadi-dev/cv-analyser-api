"""PasswordReset ORM model."""

from app.core.database import Base
from app.models.one_time_link import OneTimeLink


class PasswordReset(OneTimeLink, Base):
    """The link that lets someone choose a new password."""

    __tablename__ = "password_resets"
