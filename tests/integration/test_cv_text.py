"""
The text of a CV, read once at upload and kept on the `cvs` row.

Analyses start from that text instead of parsing the file each time. A CV that
has none yet (uploaded before the column existed, or unreadable at the time)
is read from its file on first use and the result is kept.
"""

import uuid
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from app.api.v1.cvs import upload_cv
from app.core.config import settings
from app.core.exceptions import CVTextUnreadableError, NotFoundError, UnprocessableError
from app.models.cv import CV
from app.models.user import User
from app.repositories.cv_repo import CVRepository
from app.services.cv_service import CVService

CV_TEXT = "Jean Dupont, développeur Python, FastAPI, PostgreSQL."


def make_pdf(text: str) -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text)
    return doc.tobytes()


def upload(name: str, content: bytes, content_type: str) -> UploadFile:
    return UploadFile(
        file=BytesIO(content),
        filename=name,
        size=len(content),
        headers=Headers({"content-type": content_type}),
    )


@pytest.fixture
def uploads(tmp_path, monkeypatch) -> Path:
    """Sends file storage to a throwaway folder."""
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    return tmp_path


@pytest.fixture
async def other_user(db_session) -> User:
    user = User(email=f"other-{uuid.uuid4()}@example.test", auth_provider="local", is_active=True)
    db_session.add(user)
    await db_session.flush()
    return user


async def stored_cv(db_session, cv_id) -> CV:
    cv = await CVRepository(db_session).get_by_id(cv_id)
    assert cv is not None
    return cv


class TestTextKeptAtUpload:
    async def test_a_pdf_upload_stores_its_text(self, db_session, test_user, uploads):
        created = await upload_cv(
            file=upload("cv.pdf", make_pdf(CV_TEXT), "application/pdf"),
            user_id=str(test_user.id),
            db=db_session,
        )

        cv = await stored_cv(db_session, created.id)
        assert cv.extracted_text is not None
        assert "Python" in cv.extracted_text and "Dupont" in cv.extracted_text

    async def test_a_text_upload_stores_its_text(self, db_session, test_user, uploads):
        created = await upload_cv(
            file=upload("cv.txt", CV_TEXT.encode(), "text/plain"),
            user_id=str(test_user.id),
            db=db_session,
        )
        assert (await stored_cv(db_session, created.id)).extracted_text == CV_TEXT

    async def test_an_unreadable_file_is_still_kept_without_text(
        self, db_session, test_user, uploads
    ):
        """Not a valid PDF: the upload succeeds, the failure is for later."""
        created = await upload_cv(
            file=upload("cv.pdf", b"this is not a pdf", "application/pdf"),
            user_id=str(test_user.id),
            db=db_session,
        )
        assert (await stored_cv(db_session, created.id)).extracted_text is None

    async def test_the_response_does_not_carry_the_text(self, db_session, test_user, uploads):
        """It can be long, and the list never shows it."""
        created = await upload_cv(
            file=upload("cv.txt", CV_TEXT.encode(), "text/plain"),
            user_id=str(test_user.id),
            db=db_session,
        )
        assert "extracted_text" not in created.model_dump()


class TestResolveText:
    async def test_uses_the_stored_text_without_reading_the_file(self, db_session, test_user):
        cv = CV(
            user_id=test_user.id, name="cv.pdf", file_size_kb=1, extension=".pdf",
            key="cv/does-not-exist", mime_type="application/pdf", is_default=False,
            extracted_text=CV_TEXT,
        )
        db_session.add(cv)
        await db_session.flush()

        assert await CVService(db_session).resolve_text(test_user.id, cv.id) == CV_TEXT

    async def test_reads_the_file_once_when_there_is_no_text_and_keeps_it(
        self, db_session, test_user, uploads
    ):
        created = await upload_cv(
            file=upload("cv.txt", CV_TEXT.encode(), "text/plain"),
            user_id=str(test_user.id),
            db=db_session,
        )
        cv = await stored_cv(db_session, created.id)
        cv.extracted_text = None  # as if uploaded before the column existed
        await db_session.flush()

        text = await CVService(db_session).resolve_text(test_user.id, cv.id)

        assert text == CV_TEXT
        assert (await stored_cv(db_session, cv.id)).extracted_text == CV_TEXT

    async def test_refuses_a_cv_with_no_text_and_no_readable_file(self, db_session, test_user):
        cv = CV(
            user_id=test_user.id, name="gone.pdf", file_size_kb=1, extension=".pdf",
            key="cv/gone", mime_type="application/pdf", is_default=False,
        )
        db_session.add(cv)
        await db_session.flush()

        with pytest.raises(CVTextUnreadableError) as caught:
            await CVService(db_session).resolve_text(test_user.id, cv.id)

        # Still a 422, but with a code the client can act on.
        assert isinstance(caught.value, UnprocessableError)
        assert caught.value.status_code == 422
        assert caught.value.error_code == "CV_TEXT_UNREADABLE"
        assert caught.value.context == {"cv_id": str(cv.id)}

    async def test_refuses_someone_elses_cv(self, db_session, test_user, other_user):
        foreign = CV(
            user_id=other_user.id, name="theirs.pdf", file_size_kb=1, extension=".pdf",
            key="cv/theirs", mime_type="application/pdf", is_default=False,
            extracted_text=CV_TEXT,
        )
        db_session.add(foreign)
        await db_session.flush()

        with pytest.raises(NotFoundError):
            await CVService(db_session).resolve_text(test_user.id, foreign.id)
