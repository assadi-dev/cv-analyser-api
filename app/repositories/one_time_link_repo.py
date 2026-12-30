"""The links sent by e-mail: to reset a password, to confirm an address."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_token
from app.models.email_verification import EmailVerification
from app.models.password_reset import PasswordReset


class OneTimeLinkRepository[Link: (PasswordReset, EmailVerification)]:
    def __init__(self, model: type[Link], db: AsyncSession) -> None:
        self.model = model
        self.db = db

    async def create(self, user_id: uuid.UUID, lifetime: timedelta) -> str:
        """
        The token to put in the link: only its hash is kept. The previous link of
        this account stops working.
        """
        token = secrets.token_urlsafe(32)
        values = {"token_hash": hash_token(token), "expires_at": datetime.now(UTC) + lifetime}
        await self.db.execute(
            insert(self.model)
            .values(user_id=user_id, **values)
            .on_conflict_do_update(index_elements=[self.model.user_id], set_=values)
        )
        return token

    async def drop(self, user_id: uuid.UUID) -> None:
        """The link of this account stops working."""
        await self.db.execute(delete(self.model).where(self.model.user_id == user_id))

    async def take(self, token: str) -> uuid.UUID | None:
        """
        Uses a link up and gives its account, or None when it does not work.

        A link sent twice at once waits for the lock, then finds the row gone.
        """
        result = await self.db.execute(
            select(self.model).where(self.model.token_hash == hash_token(token)).with_for_update()
        )
        link = result.scalar_one_or_none()
        if link is None or link.expires_at <= datetime.now(UTC):
            return None
        await self.db.delete(link)
        return link.user_id
