"""The sessions of an account: one per device, each kept alive by its refresh token."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import ExpiredTokenError, InvalidTokenError
from app.core.logging import get_logger
from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_token,
    read_refresh_token,
)
from app.models.auth_session import AuthSession
from app.models.user import User
from app.repositories.auth_session_repo import AuthSessionRepository
from app.repositories.user_repo import UserRepository
from app.schemas.auth import AuthTokens, ClientId

logger = get_logger(__name__)


class SessionService:
    """
    Every method commits before it returns: `get_db` only does so once the answer
    is sent, when the client may already be using its new token.
    """

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = AuthSessionRepository(db)
        self.user_repo = UserRepository(db)

    async def open(self, user: User, client: ClientId | str) -> AuthTokens:
        await self.repo.delete_expired_of(user.id)
        session = AuthSession(id=uuid.uuid4(), user_id=user.id, client=str(client))
        self.db.add(session)
        return await self._issue(session)

    async def renew(self, refresh_token: str) -> AuthTokens:
        """
        Trades a refresh token for a new pair.

        A token the API did sign, but that is no longer the one of its session, was
        already used: it may have been stolen, so the session closes for everyone.
        """
        session = await self.repo.get_locked(read_refresh_token(refresh_token))
        if session is None:
            raise InvalidTokenError(detail="Session closed")

        user = await self.user_repo.get_user_by_id(session.user_id)
        is_reused = session.refresh_token_hash != hash_token(refresh_token)
        if is_reused or user is None or not user.is_active:
            await self.repo.delete(session)
            await self.db.commit()
            logger.warning(
                "Session closed on renewal",
                extra={"user_id": str(session.user_id), "token_reused": is_reused},
            )
            raise InvalidTokenError(detail="Session closed")

        return await self._issue(session)

    async def close(self, refresh_token: str) -> None:
        """Signs one device out. Already signed out is fine."""
        try:
            session_id = read_refresh_token(refresh_token)
        except ExpiredTokenError:
            return
        session = await self.repo.get_locked(session_id)
        if session:
            await self.repo.delete(session)
            await self.db.commit()

    async def close_all(self, user_id: uuid.UUID) -> None:
        """Signs every device out."""
        await self.repo.delete_all_of(user_id)
        await self.db.commit()

    async def _issue(self, session: AuthSession) -> AuthTokens:
        """A new pair, whose refresh token replaces the previous one."""
        refresh_lifetime = timedelta(days=settings.refresh_token_expire_days)
        refresh_token = create_refresh_token(session.user_id, session.id)
        session.refresh_token_hash = hash_token(refresh_token)
        session.expires_at = datetime.now(UTC) + refresh_lifetime
        await self.db.commit()

        return AuthTokens(
            access_token=create_access_token(session.user_id, session.id),
            expires_in=settings.access_token_expire_minutes * 60,
            refresh_token=refresh_token,
            refresh_expires_in=int(refresh_lifetime.total_seconds()),
        )
