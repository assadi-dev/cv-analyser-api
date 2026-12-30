from app.repositories.user_repo import UserRepository
from app.core.exceptions import InvalidTokenError
from app.schemas.user import UserResponse
from app.core.exceptions import BadRequestError
from app.schemas.auth import RemoveUserRequest
from app.services.auth_service import AuthService

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.database import get_db
from app.core.dependencies import get_current_session_id, get_current_user_id
from app.core.rate_limit import AttemptLimiter
from app.schemas.auth import ChangeEmailRequest, ChangeEmailResponse
from app.services.email_change_service import EmailChangeService, send_email_changed
from app.services.email_verification_service import send_verification_link
from app.core.logging import get_logger
from app.schemas.common import MessageResponse

logger = get_logger(__name__)
router = APIRouter(prefix="/account", tags=["Account"])

# Each call checks a password, and a change sends e-mails to an address nobody proved.
email_changes = AttemptLimiter(limit=5, window_seconds=15 * 60)


@router.post(
    "/email",
    response_model=ChangeEmailResponse,
    summary="Change the address of the account",
    description=(
        "Takes effect at once, and signs the other devices out. The old address is told, and the "
        "new one receives a link to confirm it. Refused for an account created with Google."
    ),
)
async def change_email(
    body: ChangeEmailRequest,
    tasks: BackgroundTasks,
    user_id: str = Depends(get_current_user_id),
    session_id: uuid.UUID = Depends(get_current_session_id),
    db: AsyncSession = Depends(get_db),
) -> ChangeEmailResponse:
    email_changes.hit(user_id)
    user, old_email = await EmailChangeService(db).change(
        uuid.UUID(user_id), session_id, body.email, body.password
    )
    tasks.add_task(send_email_changed, old_email, user.first_name, body.email, datetime.now(UTC))
    tasks.add_task(send_verification_link, user.id)
    return ChangeEmailResponse(email=user.email)

@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get current user's full profile",
)
async def get_me(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:

    repo = UserRepository(db)
    user = await repo.get_user_with_preferences(uuid.UUID(user_id))
    if user is None:
        # The account was removed from another device: this one has to sign in again.
        raise InvalidTokenError(detail="Account removed")

    return UserResponse.model_validate(user)



@router.post("/remove", response_model=MessageResponse, summary="Remove user account")
async def remove_user(
    body: RemoveUserRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
) :
    """
    Remove account.
    """
    if not body.confirm:
        raise BadRequestError(detail="Account removal must be confirmed")

    auth_service = AuthService(db)
    await auth_service.remove_user(user_id=user_id)
    return MessageResponse(message="User account removed successfully")