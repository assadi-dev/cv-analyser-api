"""Auth schemas: accounts, sessions, and the former token exchange."""

from datetime import datetime
from typing import Annotated

from pydantic import ConfigDict, EmailStr, Field, SecretStr, StringConstraints, field_validator

from app.schemas.common import AppBaseModel
from app.schemas.encryption import DecryptionPayload


class Credentials(AppBaseModel):
    # The base model strips every string: a password must be taken as typed.
    model_config = ConfigDict(str_strip_whitespace=False)

    password: SecretStr = Field(max_length=128)


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class RegisterRequest(Credentials):
    """A new account. The password follows the rules shown by the sign-up form."""

    email: Annotated[
        EmailStr, StringConstraints(strip_whitespace=True, max_length=255, to_lower=True)
    ]
    first_name: Name
    last_name: Name
    professional_title: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=200)
    ] | None = None

    @field_validator("password")
    @classmethod
    def is_strong_enough(cls, value: SecretStr) -> SecretStr:
        password = value.get_secret_value()
        if (
            len(password) < 8
            or not any(char.isupper() for char in password)
            or not any(char.isdigit() for char in password)
        ):
            raise ValueError("At least 8 characters, an uppercase letter and a digit")
        return value


class LoginRequest(Credentials):
    # Not checked as an address: whatever is wrong with it, the answer is the same.
    email: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=255, to_lower=True)
    ]


class GoogleLoginRequest(AppBaseModel):
    id_token: str = Field(max_length=4096, description="The ID token given by Google to the app")


class RefreshTokenRequest(AppBaseModel):
    """To renew a session, or to close it."""

    refresh_token: str = Field(max_length=2048)


class AuthTokens(AppBaseModel):
    """A session just opened or renewed. Lifetimes are in seconds, as in OAuth2."""

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str = Field(description="Works once: each renewal gives a new one")
    refresh_expires_in: int


class RemoveUserRequest(AppBaseModel):
    """Request body for removing a user."""

    confirm: bool = Field(False, description="Confirmation")  


class TokenExchangeRequest(DecryptionPayload):
    """Request body for the token exchange endpoint."""
    pass



class TokenResponse(AppBaseModel):
    """Response after a successful token exchange."""

    token: str = Field(description="FastAPI autonomous JWT token")
    type: str = Field(default="bearer")
    expires_at: datetime = Field(description="Token validity in days")
    expires_in_days: int = Field(description="Token validity in days")


class UserSessionInfo(AppBaseModel):
    """Minimal user info returned alongside the token."""

    id: str
    email: str
    first_name: str | None = None
    last_name: str | None = None
    avatar_url: str | None = None


class JWTPayload(AppBaseModel):
    sub: str = Field(description="User ID")
    iat: datetime = Field(description="Token issuance time")
    exp: datetime = Field(description="Token expiration time")
    type: str = Field(description="Token type")
