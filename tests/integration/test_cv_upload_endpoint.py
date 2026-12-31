"""
What POST /cvs/upload actually keeps: the file on disk and a row in `cvs`.

Contrast with the temporary analysis (`CVService.extract_cv_text`), which
writes the upload to a scratch path and deletes it right away.
"""

from io import BytesIO
from pathlib import Path

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from app.api.v1.cvs import list_cvs, upload_cv
from app.core.config import Settings, settings
from app.core.exceptions import FileTooLargeError
from app.repositories.cv_repo import CVRepository
from app.schemas.cv import CVResponse

PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def pdf_upload(name: str = "mon-cv.pdf") -> UploadFile:
    return UploadFile(
        file=BytesIO(PDF),
        filename=name,
        size=len(PDF),
        headers=Headers({"content-type": "application/pdf"}),
    )


async def test_upload_keeps_the_file_and_creates_the_row(db_session, test_user, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    created = await upload_cv(file=pdf_upload(), user_id=str(test_user.id), db=db_session)

    assert isinstance(created, CVResponse)
    assert created.name == "mon-cv.pdf"
    # The bytes are on disk, under the user's folder.
    stored = [p for p in Path(tmp_path).rglob("*") if p.is_file()]
    assert len(stored) == 1
    assert stored[0].read_bytes() == PDF
    assert str(test_user.id) in str(stored[0])

    # And the CV shows up in the user's list.
    listed = await list_cvs(user_id=str(test_user.id), db=db_session)
    assert [cv.id for cv in listed] == [created.id]
    # The JSON the front receives has no `url` — the front DTO must not require one.
    assert "url" not in created.model_dump()


# The limit the application announces (MAX_CV_SIZE_MB in its src/lib/cv-file.ts).
ANNOUNCED_MB = 5


def test_default_and_example_carry_the_announced_limit():
    assert Settings.model_fields["max_cv_size_mb"].default == ANNOUNCED_MB
    example = Path(__file__).parents[2] / ".env.example"
    assert f"MAX_CV_SIZE_MB={ANNOUNCED_MB}" in example.read_text().splitlines()


def sized_upload(size: int) -> UploadFile:
    return UploadFile(
        file=BytesIO(PDF.ljust(size, b" ")),
        filename="cv.pdf",
        size=size,
        headers=Headers({"content-type": "application/pdf"}),
    )


async def test_upload_accepts_a_file_at_the_limit_and_refuses_one_byte_more(
    db_session, test_user, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "max_cv_size_mb", ANNOUNCED_MB)
    limit = ANNOUNCED_MB * 1024 * 1024

    with pytest.raises(FileTooLargeError) as refused:
        await upload_cv(file=sized_upload(limit + 1), user_id=str(test_user.id), db=db_session)
    assert refused.value.status_code == 413
    assert not [p for p in Path(tmp_path).rglob("*") if p.is_file()]

    await upload_cv(file=sized_upload(limit), user_id=str(test_user.id), db=db_session)
    assert len(await list_cvs(user_id=str(test_user.id), db=db_session)) == 1


def files_in(folder) -> list[Path]:
    return [path for path in Path(folder).rglob("*") if path.is_file()]


async def fails(*args, **kwargs):
    raise ConnectionError("the database is gone")


async def test_a_failure_after_the_commit_keeps_the_file(db_session, test_user, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    user_id = test_user.id
    monkeypatch.setattr(db_session, "refresh", fails)

    with pytest.raises(ConnectionError):
        await upload_cv(file=pdf_upload(), user_id=str(user_id), db=db_session)

    assert len(await CVRepository(db_session).list_for_user(user_id)) == 1
    assert len(files_in(tmp_path)) == 1


async def test_a_failed_commit_leaves_no_file(db_session, test_user, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    user_id = test_user.id
    monkeypatch.setattr(db_session, "commit", fails)

    with pytest.raises(ConnectionError):
        await upload_cv(file=pdf_upload(), user_id=str(user_id), db=db_session)

    assert files_in(tmp_path) == []


async def test_the_file_is_kept_when_the_database_cannot_answer(
    db_session, test_user, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    user_id = test_user.id
    monkeypatch.setattr(db_session, "commit", fails)
    monkeypatch.setattr(CVRepository, "has_key", fails)

    with pytest.raises(ConnectionError):
        await upload_cv(file=pdf_upload(), user_id=str(user_id), db=db_session)

    assert len(files_in(tmp_path)) == 1


async def test_a_file_sent_without_a_type_gets_it_from_its_name(
    db_session, test_user, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    file = UploadFile(file=BytesIO(PDF), filename="cv.pdf", size=len(PDF))

    created = await upload_cv(file=file, user_id=str(test_user.id), db=db_session)

    stored = await CVRepository(db_session).get_by_id(created.id)
    assert stored.mime_type == "application/pdf"
