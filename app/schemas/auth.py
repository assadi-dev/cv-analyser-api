"""Auth schemas: accounts and sessions."""

from typing import Annotated

from pydantic import ConfigDict, EmailStr, Field, SecretStr, StringConstraints, field_validator

from app.schemas.common import AppBaseModel


class Credentials(AppBaseModel):
    # The base model strips every string: a password must be taken as typed.
    model_config = ConfigDict(str_strip_whitespace=False)

    password: SecretStr = Field(max_length=128)


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


Email = Annotated[
    EmailStr, StringConstraints(strip_whitespace=True, max_length=255, to_lower=True)
]


class NewPassword(Credentials):
    """The password follows the rules shown by the forms of the web app."""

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


class RegisterRequest(NewPassword):
    """A new account."""

    email: Email
    first_name: Name
    last_name: Name
    professional_title: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=200)
    ] | None = None


class LoginRequest(Credentials):
    # Not checked as an address: whatever is wrong with it, the answer is the same.
    email: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=255, to_lower=True)
    ]


class ChangeEmailRequest(Credentials):
    """The new address, and the password of the account."""

    email: Email


class ChangeEmailResponse(AppBaseModel):
    email: str


class ForgotPasswordRequest(AppBaseModel):
    email: Email


class ResetPasswordRequest(NewPassword):
    token: str = Field(max_length=128, description="The one in the link of the e-mail")


class VerifyEmailRequest(AppBaseModel):
    token: str = Field(max_length=128, description="The one in the link of the e-mail")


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
