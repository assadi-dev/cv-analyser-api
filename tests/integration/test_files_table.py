"""What is known of a file is in `files`; `cvs` points to it."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.v1.cvs import delete_cv, remove_all_cvs, rename_cv, upload_cv
from app.core.config import settings
from app.models.cv import CV
from app.models.file import File
from app.schemas.cv import CVUpdateRequest
from app.services.auth_service import AuthService
from tests.factories import a_cv
from tests.integration.test_cv_upload_endpoint import PDF, pdf_upload


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))


async def files_of(db, user_id: uuid.UUID) -> list[File]:
    query = select(File).where(File.user_id == user_id).order_by(File.original_name)
    return list((await db.execute(query)).scalars())


def a_letter(user_id: uuid.UUID) -> File:
    """A file that is not a CV."""
    return File(
        user_id=user_id,
        original_name="lettre.pdf",
        size=10,
        mime_type="application/pdf",
        extension=".pdf",
        key=f"{user_id}/letters/{uuid.uuid4().hex}.pdf",
    )


async def upload(db, user, name: str = "mon-cv.pdf"):
    return await upload_cv(file=pdf_upload(name), user_id=str(user.id), db=db)


async def test_an_upload_describes_its_file(db_session, test_user):
    cv = await upload(db_session, test_user)

    [file] = await files_of(db_session, test_user.id)
    assert (file.original_name, file.size) == ("mon-cv.pdf", len(PDF))
    assert (file.mime_type, file.extension) == ("application/pdf", ".pdf")
    assert file.key.startswith(f"{test_user.id}/cv/") and file.key.endswith(".pdf")
    # The answer keeps the fields it had.
    assert (cv.key, cv.mime_type, cv.file_size_kb) == (file.key, file.mime_type, 0)


async def test_renaming_a_cv_keeps_the_name_it_was_sent_with(db_session, test_user):
    cv = await upload(db_session, test_user)

    renamed = await rename_cv(
        cv.id, CVUpdateRequest(name="Développeur"), user_id=str(test_user.id), db=db_session
    )

    assert renamed.name == "Développeur"
    assert (await files_of(db_session, test_user.id))[0].original_name == "mon-cv.pdf"


async def test_deleting_a_cv_deletes_the_row_of_its_file(db_session, test_user):
    first = await upload(db_session, test_user, "a.pdf")
    await upload(db_session, test_user, "b.pdf")

    await delete_cv(first.id, user_id=str(test_user.id), db=db_session)

    assert [file.original_name for file in await files_of(db_session, test_user.id)] == ["b.pdf"]


async def test_deleting_all_cvs_leaves_the_other_files(db_session, test_user, other_user):
    await upload(db_session, test_user)
    await upload(db_session, other_user)
    db_session.add(a_letter(test_user.id))
    await db_session.flush()

    await remove_all_cvs(user_id=str(test_user.id), db=db_session)

    assert [f.original_name for f in await files_of(db_session, test_user.id)] == ["lettre.pdf"]
    assert len(await files_of(db_session, other_user.id)) == 1
    assert not (await db_session.execute(select(CV.id).where(CV.user_id == test_user.id))).all()


async def test_removing_an_account_removes_every_file_row(db_session, test_user, other_user):
    await upload(db_session, test_user)
    await upload(db_session, other_user)
    db_session.add(a_letter(test_user.id))
    await db_session.flush()

    await AuthService(db_session).remove_user(str(test_user.id))

    assert await files_of(db_session, test_user.id) == []
    assert len(await files_of(db_session, other_user.id)) == 1


async def test_a_file_has_one_cv_at_most(db_session, test_user):
    cv = a_cv(test_user.id)
    db_session.add(cv)
    await db_session.flush()

    db_session.add(CV(user_id=test_user.id, name="copy.pdf", file_id=cv.file.id))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()
