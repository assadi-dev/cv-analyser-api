"""Accounts: sign-up, sign-in and removal."""

import secrets
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import (
    DuplicateError,
    GoogleAccountNotLinkedError,
    InvalidCredentialsError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.core.security import hash_password, verify_password
from app.factory.cv_factory import CVFactory
from app.factory.preference_factory import PreferenceFactory
from app.models.user import User
from app.repositories.job_board_repo import JobBoardRepository
from app.repositories.user_repo import UserRepository
from app.schemas.auth import AuthTokens, LoginRequest, RegisterRequest
from app.services.google_service import GoogleIdentity, read_google_token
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

    async def register(self, inputs: RegisterRequest) -> tuple[User, AuthTokens]:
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
        JobBoardRepository(self.db).add_defaults(user.id)

        tokens = await self.sessions.open(user)
        logger.info("User registered", extra={"user_id": str(user.id)})
        return user, tokens

    async def login(self, inputs: LoginRequest) -> AuthTokens:
        user = await self.user_repo.get_by_email(inputs.email)
        known_hash = user.password if user else None

        is_right = await run_in_threadpool(
            verify_password, inputs.password.get_secret_value(), known_hash or _NO_PASSWORD
        )
        if not user or not known_hash or not is_right or not user.is_active:
            raise InvalidCredentialsError()

        return await self.sessions.open(user)

    async def login_with_google(self, id_token: str) -> AuthTokens:
        """Signs in with a proof from Google, and creates the account the first time."""
        person = await read_google_token(id_token)
        user = await self._find_google_user(person) or await self._create_google_user(person)
        if not user.is_active:
            raise InvalidCredentialsError()
        return await self.sessions.open(user)

    async def _find_google_user(self, person: GoogleIdentity) -> User | None:
        if user := await self.user_repo.get_by_google_id(person.id):
            return user
        user = await self.user_repo.get_by_email(person.email)
        if user is None:
            return None
        if not self._can_link(user, person):
            logger.warning("Google account not linked", extra={"user_id": str(user.id)})
            raise GoogleAccountNotLinkedError()

        user.auth_provider_id = person.id
        user.email_verified = True
        if not user.password:
            user.auth_provider = "google"
        logger.info("Google account linked", extra={"user_id": str(user.id)})
        return user

    @staticmethod
    def _can_link(user: User, person: GoogleIdentity) -> bool:
        """
        The same e-mail is not enough. Someone may have signed up with the address of
        another person, and would keep their password on the account once linked.
        Without a password, nobody else can sign in to it.
        """
        is_free = user.auth_provider_id is None
        is_safe = user.email_verified or not user.password
        return person.owns_email and is_free and is_safe

    async def _create_google_user(self, person: GoogleIdentity) -> User:
        user = User(
            email=person.email,
            email_verified=True,
            first_name=person.first_name,
            last_name=person.last_name,
            avatar_url=person.avatar_url,
            auth_provider="google",
            auth_provider_id=person.id,
        )
        try:
            async with self.db.begin_nested():
                await self.user_repo.create_user(user)
                self.db.add(PreferenceFactory.generate_model(str(user.id)))
                JobBoardRepository(self.db).add_defaults(user.id)
        except IntegrityError as exc:
            # Created in the meantime: a double tap, or a sign-up with this address.
            existing = await self._find_google_user(person)
            if existing is None:
                raise DuplicateError(resource="User", field="email") from exc
            return existing
        logger.info("User registered with Google", extra={"user_id": str(user.id)})
        return user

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
