"""Accounts: sign-up, sign-in and removal."""

import secrets
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import DuplicateError, InvalidCredentialsError, NotFoundError
from app.core.logging import get_logger
from app.core.security import hash_password, verify_password
from app.factory.cv_factory import CVFactory
from app.factory.preference_factory import PreferenceFactory
from app.models.user import User
from app.repositories.user_repo import UserRepository
from app.schemas.auth import AuthTokens, LoginRequest, RegisterRequest
from app.services.session_service import SessionService
from app.services.upload_servive import UploadService

logger = get_logger(__name__)

# Checked when there is no password to check, so that an unknown e-mail takes as
# long to refuse as a wrong password.
_NO_PASSWORD = hash_password(secrets.token_urlsafe())


class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.user_repo = UserRepository(db)
        self.sessions = SessionService(db)
        self.upload_service = UploadService()

    async def register(self, inputs: RegisterRequest) -> AuthTokens:
        """
        Creates an account and signs it in.

        A known e-mail is always refused, even without a password: nothing proves
        yet that this person owns the address, so they cannot take the account over.
        """
        if await self.user_repo.get_by_email(inputs.email):
            raise DuplicateError(resource="User", field="email")

        password = await run_in_threadpool(hash_password, inputs.password.get_secret_value())
        user = User(
            email=inputs.email,
            password=password,
            first_name=inputs.first_name,
            last_name=inputs.last_name,
            professional_title=inputs.professional_title or None,
            auth_provider="email",
        )
        try:
            await self.user_repo.create_user(user)
        except IntegrityError as exc:
            # Someone else took the address in the meantime.
            raise DuplicateError(resource="User", field="email") from exc
        self.db.add(PreferenceFactory.generate_model(str(user.id)))

        tokens = await self.sessions.open(user)
        logger.info("User registered", extra={"user_id": str(user.id)})
        return tokens

    async def login(self, inputs: LoginRequest) -> AuthTokens:
        user = await self.user_repo.get_by_email(inputs.email)
        known_hash = user.password if user else None

        is_right = await run_in_threadpool(
            verify_password, inputs.password.get_secret_value(), known_hash or _NO_PASSWORD
        )
        if not user or not known_hash or not is_right or not user.is_active:
            raise InvalidCredentialsError()

        return await self.sessions.open(user)

    async def remove_user(self, user_id: str) -> None:
        """
        Delete a user account and everything attached to it.

        The ORM cascades on User remove the preferences, CVs, analyses, chat
        conversations (and their messages) and candidatures (and their
        contacts and kanban entries). The uploaded files are not in the
        database, so their folder is removed separately.

        Raises:
            NotFoundError: No such user.
        """
        # Parsed rather than used as-is: the id ends up in a filesystem path
        # that is removed recursively, so only a well-formed UUID may reach it.
        uid = uuid.UUID(user_id)

        user = await self.user_repo.get_user_by_id(uid)
        if not user:
            # Should not happen as it is called behind auth, but better be safe
            raise NotFoundError(resource="User", resource_id=user_id)

        await self.user_repo.delete_user(user)
        await self.db.commit()
        await self._remove_user_files(uid)
        logger.info(f"User {user_id} removed successfully")

    async def _remove_user_files(self, user_id: uuid.UUID) -> None:
        """
        Removes the user's upload folder, without ever failing the removal.

        This runs once the rows are committed, so an error raised here would
        tell the client the account removal failed when it did not — and a
        retry would then create a brand new account with another id, leaving
        this folder orphaned for good. The failure is logged loudly instead,
        with the folder, so it can be cleaned up by hand.
        """
        folder = CVFactory.get_absolute_user_folder(str(user_id))
        try:
            await self.upload_service.remove_folder_recursively(folder)
        except OSError as exc:
            logger.error(
                "User files could not be removed",
                exc_info=exc,
                extra={"user_id": str(user_id), "folder": folder},
            )
