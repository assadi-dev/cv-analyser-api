"""
Security module: password hashing, and the tokens the API signs and checks.

Three kinds of tokens, told apart by their `type` claim:
- access: opens the API for a few minutes;
- refresh: gives a new pair, once. See SessionService;
- api_token: what the former exchange (/auth/token) still gives the web app.
"""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
from pwdlib import PasswordHash

from app.core.config import settings
from app.core.exceptions import (
    ExpiredTokenError,
    InvalidTokenError,
    UnauthorizedError,
)
from app.core.logging import get_logger
from app.schemas.auth import JWTPayload

logger = get_logger(__name__)

_ACCESS = "access"
_REFRESH = "refresh"
_LEGACY = "api_token"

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

def _sign(token_type: str, user_id: str, lifetime: timedelta, **claims: str) -> str:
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


def create_access_token(user_id: uuid.UUID, session_id: uuid.UUID) -> str:
    lifetime = timedelta(minutes=settings.access_token_expire_minutes)
    return _sign(_ACCESS, str(user_id), lifetime, sid=str(session_id))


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


def decode_api_token(token: str) -> str:
    """The id of the user behind the token of an Authorization header."""
    return str(_decode(token, _ACCESS, _LEGACY)["sub"])


def create_api_token(user_id: str) -> str:
    """The long-lived token of the former exchange (/auth/token)."""
    token = _sign(_LEGACY, user_id, timedelta(days=settings.api_token_expire_days))
    logger.info("API token created", extra={"user_id": user_id})
    return token


def get_jwt_payload(token: str) -> JWTPayload:
    """The claims of a token of the former exchange."""
    return JWTPayload(**_decode(token, _LEGACY))


# ---------------------------------------------------------------------------
# Better Auth token exchange — called ONCE during login
# ---------------------------------------------------------------------------

async def verify_better_auth_session(session_token: str) -> dict[str, Any]:
    """
    Validates a better-auth session token by calling the Next.js auth endpoint.

    This is called ONLY during the token exchange (/api/v1/auth/token).
    After the exchange, FastAPI uses its own JWT — no further calls needed.

    Args:
        session_token: The session token issued by better-auth.

    Returns:
        User data dict from better-auth.

    Raises:
        UnauthorizedError: If the session is invalid or expired.
    """
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{settings.better_auth_url}/api/auth/get-session",
                headers={"Authorization": f"Bearer {session_token}"},
            )

        if response.status_code != 200:
            logger.warning(
                "better-auth session validation failed",
                extra={
                    "status_code": response.status_code,
                    "better_auth_url": settings.better_auth_url,
                    "response_text": response.text[:500] if response.text else None,
                },
            )
            raise UnauthorizedError(detail="Invalid or expired session")

        try:
            data: dict[str, Any] = response.json()
        except Exception as exc:
            logger.error(
                "Failed to parse better-auth response as JSON",
                exc_info=exc,
                extra={"response_text": response.text[:500]},
            )
            raise UnauthorizedError(detail="Invalid session response format") from exc

        if not data or not isinstance(data, dict):
            logger.warning(
                "better-auth response is empty or not a dict",
                extra={"response": str(data)[:100]},
            )
            raise UnauthorizedError(detail="Invalid session response format")

        user = data.get("user")

        if not user:
            raise UnauthorizedError(detail="No user in session response")

        return user

    except httpx.RequestError as exc:
        logger.error(
            "Failed to reach better-auth server",
            exc_info=exc,
            extra={"better_auth_url": settings.better_auth_url},
        )
        raise UnauthorizedError(detail="Authentication service unavailable") from exc
