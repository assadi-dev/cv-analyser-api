"""Checks an uploaded file and keeps it: the same for any kind of file."""

import mimetypes
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from app.core.exceptions import FileTooLargeError, UnsupportedFileTypeError
from app.services.storage import get_storage
from app.services.storage.keys import user_key


@dataclass(frozen=True)
class UploadRules:
    """What one kind of file accepts, and the folder it goes to."""

    folder: str
    extensions: Collection[str]
    max_bytes: int


@dataclass(frozen=True)
class StoredFile:
    name: str  # "<uuid>.pdf"
    path: str  # inside the user's folder, what the database keeps: "<folder>/<uuid>.pdf"
    key: str  # in the storage: "<user id>/<folder>/<uuid>.pdf"
    extension: str
    mime_type: str
    size: int
    content: bytes


class UploadService:
    def __init__(self, rules: UploadRules) -> None:
        self.rules = rules

    def check(self, file: UploadFile) -> str:
        """The extension of a file that the rules accept."""
        extension = Path(file.filename or "").suffix.lower()
        if extension not in self.rules.extensions:
            allowed = ", ".join(sorted(self.rules.extensions))
            raise UnsupportedFileTypeError(
                detail=f"Invalid file extension: {extension}. Allowed: {allowed}"
            )
        if file.size > self.rules.max_bytes:
            raise FileTooLargeError(
                detail=f"File too large: {file.size}. Allowed: {self.rules.max_bytes}"
            )
        return extension

    async def store(self, file: UploadFile, user_id: str) -> StoredFile:
        """Keeps the file under a name of our own: the one sent never reaches the storage."""
        extension = self.check(file)
        name = f"{uuid.uuid4().hex}{extension}"
        path = f"{self.rules.folder}/{name}"
        key = user_key(user_id, path)
        content = await file.read()
        # The client may send no type: the name then says it.
        mime_type = (
            file.content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        )
        await get_storage().save(key, content, mime_type)
        return StoredFile(
            name=name,
            path=path,
            key=key,
            extension=extension,
            mime_type=mime_type,
            size=file.size,
            content=content,
        )
