"""Reads the proof of identity that Google gives to our apps when someone signs in there."""

from dataclasses import dataclass
from typing import Any

import jwt
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.exceptions import AuthServiceError, ExpiredTokenError, InvalidTokenError
from app.core.logging import get_logger

logger = get_logger(__name__)

_KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_ISSUERS = ["https://accounts.google.com", "accounts.google.com"]
_REQUIRED_CLAIMS = ["sub", "aud", "iss", "exp", "iat"]
# Our clock and Google's are never quite the same.
_CLOCK_SKEW_SECONDS = 10

# Google announces its new keys ahead of time, and an unknown one is looked up anyway.
_google_keys = jwt.PyJWKClient(_KEYS_URL, lifespan=3600, timeout=5)


@dataclass(frozen=True)
class GoogleIdentity:
    # The only thing that never changes: a Google account can change its e-mail.
    id: str
    email: str
    # Google runs this mailbox: whoever signs in owns it today. Any other address
    # was only checked once, and may have changed hands since.
    owns_email: bool
    first_name: str | None = None
    last_name: str | None = None
    avatar_url: str | None = None


async def read_google_token(id_token: str) -> GoogleIdentity:
    """
    Raises:
        ExpiredTokenError, InvalidTokenError: not a proof to be trusted.
        AuthServiceError: it cannot be checked for now.
    """
    if not settings.google_client_ids:
        raise AuthServiceError(detail="Google sign-in is not configured")
    # Google's keys are fetched with a blocking call.
    return _to_identity(await run_in_threadpool(_verified_claims, id_token))


def _verified_claims(id_token: str) -> dict[str, Any]:
    try:
        claims: dict[str, Any] = jwt.decode(
            id_token,
            _google_keys.get_signing_key_from_jwt(id_token),
            algorithms=["RS256"],
            audience=settings.google_client_ids,
            issuer=_ISSUERS,
            leeway=_CLOCK_SKEW_SECONDS,
            options={"require": _REQUIRED_CLAIMS},
        )
    except jwt.PyJWKClientConnectionError as exc:
        logger.error("Google's keys could not be fetched", exc_info=exc)
        raise AuthServiceError(detail="Google cannot be reached") from exc
    except jwt.ExpiredSignatureError as exc:
        raise ExpiredTokenError() from exc
    except jwt.PyJWTError as exc:
        # The cause helps to spot a client id missing from the settings.
        logger.warning("Google token refused", extra={"cause": type(exc).__name__})
        raise InvalidTokenError() from exc
    return claims


def _to_identity(claims: dict[str, Any]) -> GoogleIdentity:
    email = str(claims.get("email") or "").strip().lower()
    # Google's own documentation shows it as a boolean and as a string.
    if not email or claims.get("email_verified") not in (True, "true"):
        raise InvalidTokenError(detail="Google has not verified this e-mail")

    return GoogleIdentity(
        id=claims["sub"],
        email=email,
        # `hd`: the organisation whose addresses Google hosts.
        owns_email=email.endswith("@gmail.com") or bool(claims.get("hd")),
        first_name=_name(claims.get("given_name")),
        last_name=_name(claims.get("family_name")),
        avatar_url=claims.get("picture") or None,
    )


def _name(value: str | None) -> str | None:
    """Cut to what the profile accepts."""
    return (value or "").strip()[:50] or None
