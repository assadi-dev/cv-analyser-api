"""PasswordReset repository."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.password_reset import PasswordReset
from app.repositories.base import BaseRepository


class PasswordResetRepository(BaseRepository[PasswordReset]):
    def __init__(self, db: AsyncSession) -> None:
        super().__init__(PasswordReset, db)

    async def replace(self, user_id: uuid.UUID, token_hash: str, expires_at: datetime) -> None:
        """Only the last link of an account works."""
        values = {"token_hash": token_hash, "expires_at": expires_at}
        await self.db.execute(
            insert(PasswordReset)
            .values(user_id=user_id, **values)
            .on_conflict_do_update(index_elements=[PasswordReset.user_id], set_=values)
        )

    async def get_locked(self, token_hash: str) -> PasswordReset | None:
        """A link sent twice at once waits here, then finds the row gone."""
        result = await self.db.execute(
            select(PasswordReset).where(PasswordReset.token_hash == token_hash).with_for_update()
        )
        return result.scalar_one_or_none()
