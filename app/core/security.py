"""
Security module: password hashing, and the tokens the API signs and checks.

Two kinds of tokens, told apart by their `type` claim:
- access: opens the API for a few minutes;
- refresh: gives a new pair, once. See SessionService.
"""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from pwdlib import PasswordHash

from app.core.config import settings
from app.core.exceptions import (
    ExpiredTokenError,
    InvalidTokenError,
)


_ACCESS = "access"
_REFRESH = "refresh"

# ---------------------------------------------------------------------------
# Password hashing (Argon2)
# ---------------------------------------------------------------------------

_password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    """Slow on purpose: call it from a thread, not from the event loop."""
    return _password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Slow on purpose: call it from a thread, not from the event loop."""
    return _password_hash.verify(plain_password, hashed_password)


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------

def _sign(token_type: str, user_id: str, lifetime: timedelta, **claims: str | int) -> str:
    now = datetime.now(UTC)
    payload = {"sub": user_id, "type": token_type, "iat": now, "exp": now + lifetime, **claims}
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def _decode(token: str, *accepted_types: str) -> dict[str, Any]:
    """Raises ExpiredTokenError, or InvalidTokenError for anything else wrong with it."""
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            options={"require": ["sub", "exp"]},
        )
        uuid.UUID(payload["sub"])
    except jwt.ExpiredSignatureError as exc:
        raise ExpiredTokenError() from exc
    except (jwt.PyJWTError, ValueError) as exc:
        raise InvalidTokenError() from exc

    if payload.get("type") not in accepted_types:
        raise InvalidTokenError(detail="Invalid token type")
    return payload


def create_access_token(
    user_id: uuid.UUID, session_id: uuid.UUID, confirm_email_by: datetime | None = None
) -> str:
    """`confirm_email_by` travels in the token, so that no request has to look it up."""
    lifetime = timedelta(minutes=settings.access_token_expire_minutes)
    limit = {"confirm_by": int(confirm_email_by.timestamp())} if confirm_email_by else {}
    return _sign(_ACCESS, str(user_id), lifetime, sid=str(session_id), **limit)


def create_refresh_token(user_id: uuid.UUID, session_id: uuid.UUID) -> str:
    """Never the same twice, thanks to `jti`."""
    lifetime = timedelta(days=settings.refresh_token_expire_days)
    return _sign(_REFRESH, str(user_id), lifetime, sid=str(session_id), jti=uuid.uuid4().hex)


def read_refresh_token(token: str) -> uuid.UUID:
    """The id of the session the token was made for."""
    return uuid.UUID(_decode(token, _REFRESH)["sid"])


def hash_token(token: str) -> str:
    """Enough for a token, which cannot be guessed. Not for a password."""
    return hashlib.sha256(token.encode()).hexdigest()


def decode_access_token(token: str) -> str:
    """The id of the user behind the token of an Authorization header."""
    return str(_decode(token, _ACCESS)["sub"])


def session_of_access_token(token: str) -> uuid.UUID:
    """The session the token belongs to."""
    return uuid.UUID(_decode(token, _ACCESS)["sid"])


def is_confirmation_overdue(token: str) -> bool:
    """Whether the address had to be confirmed by now, as known when the token was made."""
    limit = _decode(token, _ACCESS).get("confirm_by")
    return limit is not None and datetime.now(UTC).timestamp() >= limit
