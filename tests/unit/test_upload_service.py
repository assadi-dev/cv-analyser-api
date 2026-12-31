"""The uploads do not know what a CV is: another kind of file only brings its rules."""

import asyncio
import threading
import time
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from app.core.config import settings
from app.core.exceptions import FileTooLargeError, UnsupportedFileTypeError
from app.core.storage_keys import FILE_KEY, user_folder
from app.services import cv_upload_services
from app.services.storage import get_storage
from app.services.upload_servive import UploadRules, UploadService

PHOTOS = UploadRules(folder="photos", extensions=(".png",), max_bytes=10)


def photo(name: str = "Moi.PNG", content: bytes = b"pixels") -> UploadFile:
    return UploadFile(
        file=BytesIO(content),
        filename=name,
        size=len(content),
        headers=Headers({"content-type": "image/png"}),
    )


@pytest.fixture(autouse=True)
def upload_dir(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    return tmp_path


async def test_a_file_goes_to_the_folder_of_its_kind(upload_dir):
    stored = await UploadService(PHOTOS).store(photo(), "u1")

    assert stored.name.endswith(".png")
    assert stored.key == f"u1/photos/{stored.name}"
    assert stored.key == FILE_KEY.format(user_id="u1", folder="photos", filename=stored.name)
    assert (upload_dir / stored.key).read_bytes() == b"pixels"


async def test_the_folder_of_the_user_holds_every_kind(upload_dir):
    stored = await UploadService(PHOTOS).store(photo(), "u1")

    await get_storage().delete_prefix(user_folder("u1"))

    assert not (upload_dir / stored.key).exists()


@pytest.mark.parametrize(
    "file, error",
    [
        (photo("cv.pdf"), UnsupportedFileTypeError),
        (photo(content=b"x" * 11), FileTooLargeError),
    ],
)
async def test_what_the_rules_refuse_is_not_kept(upload_dir, file, error):
    with pytest.raises(error):
        await UploadService(PHOTOS).store(file, "u1")

    assert not list(upload_dir.iterdir())


async def test_the_files_are_parsed_one_at_a_time(monkeypatch):
    """PyMuPDF does not support several threads."""
    running, most, lock = 0, 0, threading.Lock()

    def slow(content: bytes, extension: str) -> str:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.02)
        with lock:
            running -= 1
        return extension

    monkeypatch.setattr(cv_upload_services, "_extract", slow)
    service = cv_upload_services.CVUploadService()

    await asyncio.gather(*(service.extract_text(b"x", ".pdf") for _ in range(5)))

    assert most == 1
