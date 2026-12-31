"""
CV parsing service — extracts plain text from PDF, DOCX, and TXT files.
"""

import uuid
from collections.abc import Coroutine
from typing import Any

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import CVTextUnreadableError, NotFoundError, StorageError
from app.core.logging import get_logger
from app.factory.cv_factory import CVFactory
from app.models.cv import CV
from app.repositories.cv_repo import CVRepository
from app.schemas.cv_upload import CVUploadResult
from app.services.cv_upload_services import CVUploadService
from app.services.storage import get_storage

logger = get_logger(__name__)


class CVService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.cv_repo = CVRepository(db)
        self.cv_upload_service = CVUploadService()

    async def get_user_cvs(self, user_id: str) -> list[CV]:
        """
        Get all CVs for a user.
        """
        pass

    async def resolve_text(self, user_id: uuid.UUID, cv_id: uuid.UUID) -> str:
        """
        The text of one of the user's CVs, ready to be analysed.

        Uses the text stored at upload. A CV uploaded before that column existed,
        or whose first read failed, is read from its file once more and the
        result kept for next time.

        Raises:
            NotFoundError:        The CV does not exist or is not the user's.
            CVTextUnreadableError: No text can be read from the file.
        """
        cv = await self.cv_repo.get_by_user_and_id(user_id, cv_id)
        if cv is None:
            raise NotFoundError(resource="CV", resource_id=str(cv_id))
        if cv.extracted_text:
            return cv.extracted_text

        try:
            # A storage that is down raises on its own: the CV is not at fault.
            content = await get_storage().read(CVFactory.get_storage_key(cv))
        except FileNotFoundError:
            logger.warning("CV file is missing", extra={"cv_id": str(cv_id)})
            text = None
        else:
            text = await self.cv_upload_service.try_extract_text(
                content, cv.extension, CVFactory.get_storage_key(cv)
            )
        if not text:
            raise CVTextUnreadableError(
                detail="No text could be extracted from the CV file.",
                context={"cv_id": str(cv_id)},
            )
        cv.extracted_text = text
        await self.db.flush()
        return text

    async def get_file(self, user_id: uuid.UUID, cv_id: uuid.UUID) -> tuple[CV, bytes]:
        """
        One of the user's CVs, and its file.

        Raises:
            NotFoundError: The CV is not the user's, or its file is gone.
            StorageError:  The storage cannot be reached.
        """
        cv = await self._owned_cv(user_id, cv_id)
        try:
            return cv, await get_storage().read(CVFactory.get_storage_key(cv))
        except FileNotFoundError:
            raise NotFoundError(resource="CV", resource_id=str(cv_id)) from None

    async def create_cv(self, user_id: str, input: CVUploadResult) -> CV:
        """
        Create a new CV for a user: the default one when they have none.
        """
        cv = CVFactory.create_from_upload_result_to_model(user_id, input)
        # Read now: a failed commit or refresh can leave the object unreadable.
        owner, path, key = cv.user_id, cv.key, CVFactory.get_storage_key(cv)
        try:
            cv.is_default = await self.cv_repo.get_default_for_user(cv.user_id) is None
            await self.cv_repo.create_cv(cv)
        except Exception:
            # No row, no file: nothing would ever delete it. But the failure may
            # come after the commit, and then the file is the one of a saved CV.
            if await self._is_not_saved(owner, path):
                await self._remove_files(get_storage().delete(key), user_id=user_id)
            raise
        return cv

    async def _is_not_saved(self, user_id: uuid.UUID, key: str) -> bool:
        """True only when the database says so: in doubt, the file is kept."""
        try:
            await self.db.rollback()
            return not await self.cv_repo.has_key(user_id, key)
        except Exception as exc:
            logger.warning(
                "CV file kept: the database cannot say if the CV was saved",
                exc_info=exc,
                extra={"user_id": str(user_id), "key": key},
            )
            return False

    async def _owned_cv(self, user_id: uuid.UUID, cv_id: uuid.UUID) -> CV:
        """One of the user's CVs. Raises NotFoundError for anybody else's."""
        cv = await self.cv_repo.get_by_user_and_id(user_id, cv_id)
        if cv is None:
            raise NotFoundError(resource="CV", resource_id=str(cv_id))
        return cv

    async def rename_cv(self, user_id: uuid.UUID, cv_id: uuid.UUID, name: str) -> CV:
        """
        Rename one of the user's CVs.
        """
        cv = await self._owned_cv(user_id, cv_id)
        cv.name = name
        await self.db.commit()
        await self.db.refresh(cv)
        return cv

    async def delete_cv(self, user_id: uuid.UUID, cv_id: uuid.UUID) -> None:
        """
        Delete one of the user's CVs and its file. The most recent of the
        others takes over when it was the default one.
        """
        cv = await self._owned_cv(user_id, cv_id)
        was_default = cv.is_default
        await self.cv_repo.delete(cv)
        if was_default:
            remaining = await self.cv_repo.list_for_user(user_id)
            if remaining:
                await self.cv_repo.set_default(user_id, remaining[0].id)
        await self.db.commit()
        await self._remove_files(
            self.cv_upload_service.unlink_cv_file(cv), user_id=str(user_id)
        )
        logger.info("CV deleted", extra={"cv_id": str(cv_id)})

    async def get_user_default_cv(self, user_id: str) -> CV:
        """
        Get the default CV for a user.
        """
        pass

    async def set_default_cv(self, user_id: uuid.UUID, cv_id: uuid.UUID) -> None:
        """
        Set a CV as the default for a user.
        """
        await self._owned_cv(user_id, cv_id)
        await self.cv_repo.set_default(user_id, cv_id)

    async def remove_all_user_cvs(self, user_id: uuid.UUID) -> None:
        """
        Remove all CVs for a user.
        """
        # The rows first: a file without a row is only clutter, the reverse is a broken CV.
        await self.cv_repo.remove_all_user_cvs(user_id)
        await self._remove_files(
            self.cv_upload_service.unlink_all_cv_files(str(user_id)), user_id=str(user_id)
        )
        logger.info("All CVs deleted", extra={"user_id": str(user_id)})

    async def extract_cv_text(self, cv_file: UploadFile) -> str:
        """
        Extract text from a CV file (PDF, DOCX or TXT) that is not kept.

        Raises:
            UnsupportedFileTypeError: The file extension is not supported.
            InternalError:            The file could not be parsed.
        """
        return await self.cv_upload_service.read_upload_text(cv_file)

    async def _remove_files(self, removal: Coroutine[Any, Any, None], user_id: str) -> None:
        """
        The rows are already gone: failing now would tell the client the
        deletion did not happen. The files are logged, to be removed by hand.
        """
        try:
            await removal
        except (OSError, StorageError) as exc:
            logger.error("CV files could not be removed", exc_info=exc, extra={"user_id": user_id})
