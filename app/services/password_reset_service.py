"""Forgotten passwords: the link sent by e-mail, then the new password."""

import secrets
from datetime import UTC, datetime, timedelta

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.database import AsyncSessionFactory
from app.core.exceptions import InvalidResetLinkError
from app.core.logging import get_logger
from app.core.security import hash_password, hash_token
from app.models.user import User
from app.repositories.password_reset_repo import PasswordResetRepository
from app.repositories.user_repo import UserRepository
from app.services.mail_service import MailService
from app.services.session_service import SessionService

logger = get_logger(__name__)

# The e-mail announces this same duration.
_LIFETIME = timedelta(hours=1)


class PasswordResetService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = PasswordResetRepository(db)
        self.user_repo = UserRepository(db)

    async def create_token(self, email: str) -> tuple[User, str] | None:
        """None when this address has no password to reset: see `_can_reset`."""
        user = await self.user_repo.get_by_email(email)
        if user is None or not self._can_reset(user):
            return None
        token = secrets.token_urlsafe(32)
        await self.repo.replace(user.id, hash_token(token), datetime.now(UTC) + _LIFETIME)
        await self.db.commit()
        return user, token

    async def reset(self, token: str, password: SecretStr) -> User:
        """Changes the password and signs every device out."""
        link = await self.repo.get_locked(hash_token(token))
        user = await self.user_repo.get_user_by_id(link.user_id) if link else None
        if (
            link is None
            or user is None
            or link.expires_at <= datetime.now(UTC)
            or not self._can_reset(user)
        ):
            raise InvalidResetLinkError()

        user.password = await run_in_threadpool(hash_password, password.get_secret_value())
        await self.repo.delete(link)
        await SessionService(self.db).close_all(user.id)  # Commits the whole change.
        logger.info("Password reset", extra={"user_id": str(user.id)})
        return user

    @staticmethod
    def _can_reset(user: User) -> bool:
        """
        Not `user.password`: an old account made with an e-mail may have none yet,
        and this is how it gets one.
        """
        return user.is_active and user.auth_provider == "email"


async def send_reset_link(email: str) -> None:
    """
    For a background task: the answer is already sent, so nothing is raised.

    Nobody is told that an address is unknown. The logs do not name it either.
    """
    try:
        async with AsyncSessionFactory() as db:
            created = await PasswordResetService(db).create_token(email)
    except Exception as exc:
        logger.error("Password reset link not created", exc_info=exc)
        return
    if created:
        user, token = created
        url = f"{settings.web_app_url}/nouveau-mot-de-passe?jeton={token}"
        await MailService().send_password_reset(user.email, user.first_name, url)


async def send_password_changed(email: str, first_name: str | None, changed_at: datetime) -> None:
    """For a background task."""
    url = f"{settings.web_app_url}/mot-de-passe-oublie"
    await MailService().send_password_changed(email, first_name, url, changed_at)
