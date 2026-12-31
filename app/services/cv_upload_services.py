import asyncio
import tempfile
from pathlib import Path

from fastapi import UploadFile

from app.core.config import settings
from app.core.logging import get_logger
from app.factory.cv_factory import CVFactory
from app.models.cv import CV
from app.schemas.cv_upload import CVUploadResult
from app.services.extract_text_service import ExtractTextService
from app.services.storage import get_storage
from app.services.upload_servive import UploadService

logger = get_logger(__name__)


def _extract(content: bytes, extension: str) -> str:
    """The parsers read a path: a scratch copy, gone even when parsing fails."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"cv{extension}"
        path.write_bytes(content)
        return ExtractTextService().extract_text(path)


class CVUploadService:
    """
    CV upload service — handles CV file uploads and validation.
    """

    def __init__(self):
        self.upload_service = UploadService()

    async def upload_cv(self, file: UploadFile, user_id: str) -> CVUploadResult:
        """Checks the file, keeps it, and reads its text when that is possible."""
        extension = self.upload_service.get_file_extension(file)
        self.upload_service.validate_file_extension(extension)
        self.upload_service.validate_file_size(file)
        name = self.upload_service.generate_file_key(file)
        key = f"{settings.cv_dir}/{name}"
        mime_type = self.upload_service.get_file_mime_type(file)
        content = await file.read()
        await get_storage().save(
            f"{user_id}/{key}", content, mime_type or "application/octet-stream"
        )
        return CVUploadResult(
            id=name,
            filename=file.filename,
            extension=extension,
            mime_type=mime_type,
            file_size_kb=self.upload_service.get_file_size(file) // 1024,
            key=key,
            # Read once, here, and kept with the CV: analyses then start from the
            # text instead of parsing the file every time.
            extracted_text=await self.try_extract_text(content, extension, f"{user_id}/{key}"),
        )

    async def extract_text(self, content: bytes, extension: str) -> str:
        # Parsing (OCR included) is blocking work: keep it off the event loop.
        return await asyncio.to_thread(_extract, content, extension)

    async def try_extract_text(self, content: bytes, extension: str, key: str) -> str | None:
        """
        None rather than an error when nothing can be read (scanned PDF,
        corrupted file): a CV that cannot be read is still a CV the user may
        want to keep, and the failure is reported later, when an analysis
        actually needs the text.
        """
        try:
            text = await self.extract_text(content, extension)
        except Exception as exc:
            logger.warning("CV text could not be extracted", exc_info=exc, extra={"key": key})
            return None
        return text.strip() or None

    async def read_upload_text(self, file: UploadFile) -> str:
        """The text of a file that is not kept: it never reaches the storage."""
        self.upload_service.validate_file_size(file)
        extension = self.upload_service.get_file_extension(file)
        return await self.extract_text(await file.read(), extension)

    async def unlink_cv_file(self, cv: CV) -> None:
        """Unlink a CV file."""
        key = CVFactory.get_storage_key(cv)
        await get_storage().delete(key)
        logger.info("CV file unlinked", extra={"cv_id": str(cv.id), "key": key})

    async def unlink_all_cv_files(self, user_id: str) -> None:
        """Unlink all CV files for a user."""
        await get_storage().delete_prefix(f"{user_id}/{settings.cv_dir}/")
        logger.info("All CV files unlinked", extra={"user_id": user_id})
