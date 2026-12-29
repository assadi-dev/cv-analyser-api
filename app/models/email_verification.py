"""EmailVerification ORM model."""

from app.core.database import Base
from app.models.one_time_link import OneTimeLink


class EmailVerification(OneTimeLink, Base):
    """The link that proves an address belongs to the person who signed up with it."""

    __tablename__ = "email_verifications"
