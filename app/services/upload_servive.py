import uuid
from pathlib import Path

from fastapi import UploadFile

from app.core.config import settings
from app.core.exceptions import FileTooLargeError, UnsupportedFileTypeError


class UploadService:
    """Checks an uploaded file, and names it."""

    def get_file_extension(self, file: UploadFile) -> str:
        return Path(file.filename or "").suffix.lower()

    def validate_file_extension(self, extension: str) -> None:
        if extension not in settings.allowed_cv_extensions:
            allowed = ", ".join(settings.allowed_cv_extensions)
            raise UnsupportedFileTypeError(
                detail=f"Invalid file extension: {extension}. Allowed: {allowed}"
            )

    def validate_file_size(self, file: UploadFile) -> None:
        if file.size > settings.max_cv_size_bytes:
            raise FileTooLargeError(
                detail=f"File too large: {file.size}. Allowed: {settings.max_cv_size_bytes}"
            )

    def generate_file_key(self, file: UploadFile) -> str:
        return f"{uuid.uuid4().hex}{self.get_file_extension(file)}"

    def get_file_size(self, file: UploadFile) -> int:
        return file.size

    def get_file_mime_type(self, file: UploadFile) -> str:
        return file.content_type
