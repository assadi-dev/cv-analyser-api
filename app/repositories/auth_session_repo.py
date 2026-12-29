"""AuthSession repository."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth_session import AuthSession
from app.repositories.base import BaseRepository


class AuthSessionRepository(BaseRepository[AuthSession]):
    def __init__(self, db: AsyncSession) -> None:
        super().__init__(AuthSession, db)

    async def get_locked(self, session_id: uuid.UUID) -> AuthSession | None:
        """Two renewals of the same session wait for each other here."""
        result = await self.db.execute(
            select(AuthSession).where(AuthSession.id == session_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def delete_all_of(self, user_id: uuid.UUID) -> None:
        await self.db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))

    async def delete_others_of(self, user_id: uuid.UUID, kept: uuid.UUID) -> None:
        """Every session of the account but this one."""
        await self.db.execute(
            delete(AuthSession).where(AuthSession.user_id == user_id, AuthSession.id != kept)
        )

    async def delete_expired_of(self, user_id: uuid.UUID) -> None:
        await self.db.execute(
            delete(AuthSession).where(
                AuthSession.user_id == user_id, AuthSession.expires_at < datetime.now(UTC)
            )
        )
