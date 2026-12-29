"""Confirming that an address belongs to the person who signed up with it."""

import uuid
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionFactory
from app.core.exceptions import InvalidVerificationLinkError
from app.core.logging import get_logger
from app.models.email_verification import EmailVerification
from app.models.user import User
from app.repositories.one_time_link_repo import OneTimeLinkRepository
from app.repositories.user_repo import UserRepository
from app.services.mail_service import MailService

logger = get_logger(__name__)

# The e-mail announces this same duration.
_LIFETIME = timedelta(hours=24)


class EmailVerificationService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.links = OneTimeLinkRepository(EmailVerification, db)
        self.user_repo = UserRepository(db)

    async def create_token(self, user_id: uuid.UUID) -> tuple[User, str] | None:
        """None when there is nothing left to confirm."""
        user = await self.user_repo.get_user_by_id(user_id)
        if user is None or not user.is_active or user.email_verified:
            return None
        token = await self.links.create(user.id, _LIFETIME)
        await self.db.commit()
        return user, token

    async def confirm(self, token: str) -> tuple[User, bool]:
        """The account, and whether this link is what confirmed it."""
        user_id = await self.links.take(token)
        user = await self.user_repo.get_user_by_id(user_id) if user_id else None
        if user is None or not user.is_active:
            raise InvalidVerificationLinkError()

        is_new = not user.email_verified
        user.email_verified = True
        await self.db.commit()
        logger.info("E-mail confirmed", extra={"user_id": str(user.id)})
        return user, is_new


async def send_verification_link(user_id: uuid.UUID) -> None:
    """For a background task: the answer is already sent, so nothing is raised."""
    try:
        async with AsyncSessionFactory() as db:
            created = await EmailVerificationService(db).create_token(user_id)
    except Exception as exc:
        logger.error("Verification link not created", exc_info=exc)
        return
    if created:
        user, token = created
        url = f"{settings.web_app_url}/confirmer-adresse?jeton={token}"
        mail = MailService()
        # Someone who replaced their address did not just create an account.
        send = mail.send_new_address if user.email_changed_at else mail.send_verification
        await send(user.email, user.first_name, url)


async def send_account_ready(email: str, first_name: str | None) -> None:
    """For a background task."""
    await MailService().send_account_ready(email, first_name, f"{settings.web_app_url}/dashboard")
