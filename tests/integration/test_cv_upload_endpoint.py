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
