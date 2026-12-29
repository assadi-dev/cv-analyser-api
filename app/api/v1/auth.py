"""
Auth router: accounts and sessions, for the web app and a mobile app alike.
"""

import secrets
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.core.rate_limit import AttemptLimiter
from app.schemas.auth import (
    AuthTokens,
    ForgotPasswordRequest,
    GoogleLoginRequest,
    LoginRequest,
    RefreshTokenRequest,
    RegisterRequest,
    ResetPasswordRequest,
    VerifyEmailRequest,
)
from app.schemas.common import MessageResponse
from app.services.auth_service import AuthService
from app.services.email_verification_service import (
    EmailVerificationService,
    send_account_ready,
    send_verification_link,
)
from app.services.password_reset_service import (
    PasswordResetService,
    send_password_changed,
    send_reset_link,
)
from app.services.session_service import SessionService

router = APIRouter(prefix="/auth", tags=["Authentication"])

_WINDOW_SECONDS = 15 * 60
# One password being guessed. Tied to the address too, so that nobody can lock
# someone else out by failing on purpose.
account_attempts = AttemptLimiter(limit=5, window_seconds=_WINDOW_SECONDS)
# Many accounts being tried, or created, from one place.
address_attempts = AttemptLimiter(limit=50, window_seconds=_WINDOW_SECONDS)
# E-mails sent to one person, who may not have asked for them.
link_requests = AttemptLimiter(limit=3, window_seconds=_WINDOW_SECONDS)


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
    description="An e-mail follows, with a link to confirm the address.",
)
async def register(
    body: RegisterRequest,
    tasks: BackgroundTasks,
    address: str = Depends(client_address),
    db: AsyncSession = Depends(get_db),
) -> AuthTokens:
    address_attempts.hit(address)
    user, tokens = await AuthService(db).register(body)
    tasks.add_task(send_verification_link, user.id)
    return tokens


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
    "/forgot-password",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask for a link to choose a new password",
    description=(
        "Always gives the same answer, before looking for the account. Only an account created "
        "with an e-mail and a password receives a link, which works once and for one hour."
    ),
)
async def forgot_password(
    body: ForgotPasswordRequest,
    tasks: BackgroundTasks,
    address: str = Depends(client_address),
) -> MessageResponse:
    address_attempts.hit(address)
    link_requests.hit(f"{address} {body.email}")
    tasks.add_task(send_reset_link, body.email)
    return MessageResponse(
        message="If an account exists for this email, a reset link will be sent."
    )


@router.post(
    "/reset-password",
    response_model=MessageResponse,
    summary="Choose a new password",
    description=(
        "Takes the token of the link. Every device is signed out, and access tokens still "
        "work until they expire, a few minutes later."
    ),
)
async def reset_password(
    body: ResetPasswordRequest,
    tasks: BackgroundTasks,
    address: str = Depends(client_address),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    address_attempts.hit(address)
    user = await PasswordResetService(db).reset(body.token, body.password)
    address_attempts.undo(address)
    tasks.add_task(send_password_changed, user.email, user.first_name, datetime.now(UTC))
    return MessageResponse(message="Password updated successfully")


@router.post(
    "/resend-verification",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask for another link to confirm the address",
    description="Only the last link works. Nothing is sent when the address is confirmed.",
)
async def resend_verification(
    tasks: BackgroundTasks,
    user_id: str = Depends(get_current_user_id),
) -> MessageResponse:
    link_requests.hit(f"verification {user_id}")
    tasks.add_task(send_verification_link, uuid.UUID(user_id))
    return MessageResponse(message="If your email is not verified yet, a new link will be sent.")


@router.post(
    "/verify-email",
    response_model=MessageResponse,
    summary="Confirm the address",
    description="Takes the token of the link, which works once and for 24 hours.",
)
async def verify_email(
    body: VerifyEmailRequest,
    tasks: BackgroundTasks,
    address: str = Depends(client_address),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    address_attempts.hit(address)
    user, is_new = await EmailVerificationService(db).confirm(body.token)
    address_attempts.undo(address)
    # Not a new account when it is a new address that was just confirmed.
    if is_new and user.email_changed_at is None:
        tasks.add_task(send_account_ready, user.email, user.first_name)
    return MessageResponse(message="Email verified successfully")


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
