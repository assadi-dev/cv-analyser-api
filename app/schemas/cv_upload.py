

from typing import Any
from pydantic import Field, field_validator
from app.schemas.common import AppBaseModel



class CVUploadResult(AppBaseModel):
    id:str = Field(..., description="CV ID")
    filename: str = Field(..., description="CV filename")
    extension: str = Field(..., description="CV extension")
    mime_type: str = Field(..., description="CV mime type")
    size: int = Field(..., description="CV file size in bytes")
    key: str = Field(..., description="Path of the file in the storage")
    extracted_text: str | None = Field(
        default=None,
        description="Text read from the file — None when it could not be read",
    )

    @classmethod
    def from_dict(cls, data: dict) -> "CVUploadResult":
        return cls(**data)

        

