"""Replacing the address of an account, which is also what it signs in with."""

import uuid
from datetime import UTC, datetime

from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.exceptions import (
    DuplicateError,
    EmailChangeNotAllowedError,
    InvalidTokenError,
    UnchangedEmailError,
    WrongPasswordError,
)
from app.core.logging import get_logger
from app.core.security import verify_password
from app.models.email_verification import EmailVerification
from app.models.password_reset import PasswordReset
from app.models.user import User
from app.repositories.auth_session_repo import AuthSessionRepository
from app.repositories.one_time_link_repo import OneTimeLinkRepository
from app.repositories.user_repo import UserRepository
from app.services.mail_service import MailService

logger = get_logger(__name__)


class EmailChangeService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.user_repo = UserRepository(db)

    async def change(
        self, user_id: uuid.UUID, session_id: uuid.UUID, email: str, password: SecretStr
    ) -> tuple[User, str]:
        """
        Takes effect at once. Gives the account and the address it had.

        The links already sent to that address stop working, and the other devices
        are signed out.
        """
        user = await self.user_repo.get_user_by_id(user_id)
        if user is None or not user.is_active:
            raise InvalidTokenError(detail="Account removed")
        if user.auth_provider != "email":
            raise EmailChangeNotAllowedError()

        known_hash = user.password
        if not known_hash or not await run_in_threadpool(
            verify_password, password.get_secret_value(), known_hash
        ):
            raise WrongPasswordError()
        if email == user.email:
            raise UnchangedEmailError()
        if await self.user_repo.get_by_email(email):
            raise DuplicateError(resource="User", field="email")

        old_email = user.email
        user.email = email
        # An address never confirmed keeps its first deadline, or changing it again
        # and again would put the confirmation off for ever.
        if user.email_verified:
            user.email_changed_at = datetime.now(UTC)
            user.email_verified = False
        for model in (PasswordReset, EmailVerification):
            await OneTimeLinkRepository(model, self.db).drop(user.id)
        await AuthSessionRepository(self.db).delete_others_of(user.id, session_id)
        try:
            await self.db.commit()
        except IntegrityError as exc:
            # Someone else took the address in the meantime.
            await self.db.rollback()
            raise DuplicateError(resource="User", field="email") from exc
        logger.info("E-mail address changed", extra={"user_id": str(user.id)})
        return user, old_email


async def send_email_changed(
    old_email: str, first_name: str | None, new_email: str, changed_at: datetime
) -> None:
    """For a background task. Goes to the address that no longer signs in."""
    await MailService().send_email_changed(
        old_email, first_name, new_email, f"{settings.web_app_url}/login", changed_at
    )
