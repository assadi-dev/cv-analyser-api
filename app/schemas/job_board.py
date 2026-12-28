"""Job board schemas."""

from typing import Annotated, Literal

from pydantic import StringConstraints, field_validator

from app.schemas.common import AppBaseModel, IDSchema, TimestampSchema

JobBoardSort = Literal["name", "created_at"]

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Logo = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2048)]


class _Optionals(AppBaseModel):
    description: Description | None = None
    logo: Logo | None = None

    @field_validator("description", "logo")
    @classmethod
    def empty_is_none(cls, value: str | None) -> str | None:
        return value or None

    @field_validator("logo")
    @classmethod
    def is_a_web_address(cls, value: str | None) -> str | None:
        if value and not value.startswith(("http://", "https://")):
            raise ValueError("logo must be a valid HTTP/HTTPS URL")
        return value


class JobBoardCreate(_Optionals):
    name: Name
    is_favorite: bool = False


class JobBoardUpdate(_Optionals):
    """Partial: an absent field is left alone, a null one clears description or logo."""

    name: Name | None = None
    is_favorite: bool | None = None


class JobBoardResponse(IDSchema, TimestampSchema):
    name: str
    description: str | None
    logo: str | None
    is_favorite: bool
