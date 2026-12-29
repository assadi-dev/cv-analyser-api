"""
FastAPI dependency injection helpers.

Reusable dependencies for authentication, pagination, and common patterns.
"""

import uuid
from zoneinfo import ZoneInfo

from fastapi import Depends, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.database import AsyncSessionFactory
from app.core.exceptions import EmailNotVerifiedError, UnauthorizedError, ValidationError
from app.core.security import (
    decode_access_token,
    is_confirmation_overdue,
    session_of_access_token,
)
from app.repositories.user_repo import UserRepository

# ---------------------------------------------------------------------------
# Auth scheme
# ---------------------------------------------------------------------------

_bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user_id(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> str | None:
    """
    FastAPI dependency — extracts and validates the access token from Authorization header.

    Returns the authenticated user's ID (UUID string).

    Raises:
        UnauthorizedError: No token provided or token is invalid.

    Usage:
        @router.get("/items")
        async def list_items(user_id: str = Depends(get_current_user_id)):
            ...
    """
    if credentials is None:
        raise UnauthorizedError(detail="Authorization header is missing")

    return decode_access_token(credentials.credentials)


async def get_current_session_id(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> uuid.UUID:
    """The session the request is made with: this device."""
    if credentials is None:
        raise UnauthorizedError(detail="Authorization header is missing")
    return session_of_access_token(credentials.credentials)


async def require_confirmed_email(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    user_id: str = Depends(get_current_user_id),
) -> None:
    """
    Refuses an account whose address is still not confirmed after the time given.

    The token says so without a query. It can be a few minutes old, though: before
    refusing, the database tells whether the address was confirmed since.
    """
    if credentials is None or not is_confirmation_overdue(credentials.credentials):
        return
    # Its own session, closed at once: the one of the request may last as long as a stream.
    async with AsyncSessionFactory() as db:
        user = await UserRepository(db).get_user_by_id(uuid.UUID(user_id))
    if user and not user.email_verified:
        raise EmailNotVerifiedError()


# ---------------------------------------------------------------------------
# Time zone
# ---------------------------------------------------------------------------

def get_user_zone(
    timezone: str = Query(default="Europe/Paris", max_length=64, description="IANA name, e.g. Europe/Paris"),
) -> ZoneInfo:
    """The user's time zone: it decides when their weeks and months start."""
    try:
        return ZoneInfo(timezone)
    # An unknown name, or one that is not a name at all (a path, a folder).
    except (KeyError, ValueError, OSError):
        raise ValidationError(detail="Unknown time zone") from None


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------

class PaginationParams:
    """
    Standard pagination dependency.

    Usage:
        @router.get("/items")
        async def list_items(pagination: PaginationParams = Depends()):
            offset = pagination.offset
            limit  = pagination.limit
    """

    def __init__(
        self,
        page: int = 1,
        page_size: int = 20,
    ) -> None:
        self.page = max(1, page)
        self.page_size = min(max(1, page_size), 100)

    @property
    def offset(self) -> int:
        """SQL OFFSET value."""
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        """SQL LIMIT value."""
        return self.page_size
