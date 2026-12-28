"""
Auth router: accounts and sessions, for the web app and a mobile app alike.

`/auth/token` is the former exchange with better-auth. It trusts whoever calls it
about who the user is: it must go before the API is reachable from outside.
"""

import secrets
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.core.logging import get_logger
from app.core.rate_limit import AttemptLimiter
from app.factory.token_response_factory import TokenResponseFactory
from app.factory.user_factory import UserFactory
from app.repositories.preference_repo import PreferenceRepository
from app.repositories.user_repo import UserRepository
from app.schemas.auth import (
    AuthTokens,
    GoogleLoginRequest,
    LoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    TokenExchangeRequest,
    TokenResponse,
)
from app.services.auth_service import AuthService
from app.services.encryption_serrvice import EncryptionService
from app.services.session_service import SessionService

logger = get_logger(__name__)
router = APIRouter(prefix="/auth", tags=["Authentication"])

_WINDOW_SECONDS = 15 * 60
# One password being guessed. Tied to the address too, so that nobody can lock
# someone else out by failing on purpose.
account_attempts = AttemptLimiter(limit=5, window_seconds=_WINDOW_SECONDS)
# Many accounts being tried, or created, from one place.
address_attempts = AttemptLimiter(limit=50, window_seconds=_WINDOW_SECONDS)


def client_address(
    request: Request,
    x_web_key: Annotated[str, Header(include_in_schema=False)] = "",
    x_visitor_address: Annotated[str, Header(include_in_schema=False)] = "",
) -> str:
    """
    Where the attempt comes from.

    The web app calls from its server: without the address of the visitor, all of
    them would share one limit. Only that server is believed, or anyone could
    change address at each attempt.
    """
    is_web_server = settings.web_server_key and secrets.compare_digest(
        x_web_key.encode(), settings.web_server_key.encode()
    )
    if is_web_server and x_visitor_address:
        return x_visitor_address
    return request.client.host if request.client else "unknown"


@router.post(
    "/register",
    response_model=AuthTokens,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account and sign in",
)
async def register(
    body: RegisterRequest,
    address: str = Depends(client_address),
    db: AsyncSession = Depends(get_db),
) -> AuthTokens:
    address_attempts.hit(address)
    return await AuthService(db).register(body)


@router.post("/login", response_model=AuthTokens, summary="Sign in with an e-mail and a password")
async def login(
    body: LoginRequest,
    address: str = Depends(client_address),
    db: AsyncSession = Depends(get_db),
) -> AuthTokens:
    account_key = f"{address} {body.email}"
    address_attempts.hit(address)
    account_attempts.hit(account_key)

    tokens = await AuthService(db).login(body)

    address_attempts.undo(address)
    account_attempts.reset(account_key)
    return tokens


@router.post(
    "/google",
    response_model=AuthTokens,
    summary="Sign in with Google",
    description=(
        "Takes the ID token that Google gave to the app, and creates the account the first time. "
        "Answers 409 when an account has this e-mail but cannot safely be linked to Google."
    ),
)
async def login_with_google(
    body: GoogleLoginRequest,
    address: str = Depends(client_address),
    db: AsyncSession = Depends(get_db),
) -> AuthTokens:
    address_attempts.hit(address)
    tokens = await AuthService(db).login_with_google(body.id_token)
    address_attempts.undo(address)
    return tokens


@router.post(
    "/refresh",
    response_model=AuthTokens,
    summary="Renew a session",
    description=(
        "Gives a new access token and a new refresh token. The one sent stops working, "
        "and sending it again closes the session: never renew twice at the same time."
    ),
)
async def refresh(body: RefreshTokenRequest, db: AsyncSession = Depends(get_db)) -> AuthTokens:
    return await SessionService(db).renew(body.refresh_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign this device out",
    description="The access token still works until it expires, a few minutes later.",
)
async def logout(body: RefreshTokenRequest, db: AsyncSession = Depends(get_db)) -> None:
    await SessionService(db).close(body.refresh_token)


@router.post(
    "/logout-all",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign every device out",
    description="Access tokens still work until they expire, a few minutes later.",
)
async def logout_all(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await SessionService(db).close_all(uuid.UUID(user_id))


@router.post(
    "/token",
    response_model=TokenResponse,
    summary="Obtain a FastAPI API token",
    description=(
        "Called once after login on the Next.js frontend. "
        "Validates the better-auth session token, creates/syncs the user in the "
        "FastAPI database, and returns a long-lived autonomous JWT token. "
        "All subsequent API calls use this token — better-auth is never contacted again."
    ),
)
async def exchange_token(
    body: TokenExchangeRequest,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """
    Token exchange flow:
    1. Validate better-auth session token (single HTTP call to Next.js)
    2. Upsert user in FastAPI database
    3. Generate and return a FastAPI autonomous JWT
    """
    # Step 1 — Validate better-auth session

    encryptionService = EncryptionService()
    decrypted_data = encryptionService.decrypt(body)
    user_factory = UserFactory.decrypt_request_to_user_model(decrypted_data)

    # Step 2 — Upsert user in FastAPI DB
    user_repo = UserRepository(db)
    user, created = await user_repo.get_or_create_from_session(
            email=user_factory.email,
            first_name=user_factory.first_name,
            last_name=user_factory.last_name,
            avatar_url=user_factory.avatar_url,
            professional_title=user_factory.professional_title,
            auth_provider=user_factory.auth_provider,
        ) 
    

    if created:
        preference_repo = PreferenceRepository(db)
        await preference_repo.create_settings(str(user.id))
        logger.info(f"User preferences created successfully")
        logger.info("New user created via token exchange", extra={"user_id": str(user.id)})


    # Step 3 — Generate FastAPI autonomous JWT
    response = TokenResponseFactory.build_token_response(str(user.id))

    logger.info(
        "API token issued",
        extra={"user_id": str(user.id), "new_user": created},
    )

    return response
