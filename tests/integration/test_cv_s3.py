"""The CVs of an account, kept in a bucket (played by moto) instead of the disk."""

import pytest
from moto import mock_aws

from app.api.v1.cvs import (
    delete_cv,
    extract_cv,
    read_cv_file,
    remove_all_cvs,
    upload_cv,
)
from app.core.config import settings
from app.core.exceptions import NotFoundError, StorageError
from app.models.user import User
from app.repositories.cv_repo import CVRepository
from app.services.auth_service import AuthService
from app.services.cv_service import CVService
from app.services.storage.s3 import s3_client
from scripts.move_cvs_to_storage import move
from tests.integration.test_cv_upload_endpoint import PDF, pdf_upload

BUCKET = "test-bucket"


@pytest.fixture
def bucket(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "s3_bucket", BUCKET)
    monkeypatch.setattr(settings, "s3_access_key", "test")
    with mock_aws():
        client = s3_client("", "us-east-1", "test", "")
        client.create_bucket(Bucket=BUCKET)
        yield client


def keys(client) -> list[str]:
    return [item["Key"] for item in client.list_objects_v2(Bucket=BUCKET).get("Contents", [])]


async def upload(db, user: User):
    return await upload_cv(file=pdf_upload(), user_id=str(user.id), db=db)


async def test_an_upload_goes_to_the_bucket_and_comes_back(db_session, test_user, bucket, tmp_path):
    cv = await upload(db_session, test_user)

    [key] = keys(bucket)
    assert key.startswith(f"{test_user.id}/cv/") and key.endswith(".pdf")
    assert not list(tmp_path.rglob("*.pdf"))
    response = await read_cv_file(cv.id, user_id=str(test_user.id), db=db_session)
    assert response.body == PDF
    assert response.headers["content-disposition"] == "inline; filename*=utf-8''mon-cv.pdf"


async def test_deleting_a_cv_deletes_its_object(db_session, test_user, bucket):
    first = await upload(db_session, test_user)
    await upload(db_session, test_user)

    await delete_cv(first.id, user_id=str(test_user.id), db=db_session)

    assert len(keys(bucket)) == 1


async def test_deleting_all_leaves_the_other_accounts(db_session, test_user, other_user, bucket):
    await upload(db_session, test_user)
    await upload(db_session, other_user)

    await remove_all_cvs(user_id=str(test_user.id), db=db_session)

    assert [key.split("/")[0] for key in keys(bucket)] == [str(other_user.id)]


async def test_removing_an_account_empties_its_folder(db_session, test_user, other_user, bucket):
    await upload(db_session, test_user)
    await upload(db_session, other_user)
    bucket.put_object(Bucket=BUCKET, Key=f"{test_user.id}/forgotten.txt", Body=b"x")

    await AuthService(db_session).remove_user(str(test_user.id))

    assert [key.split("/")[0] for key in keys(bucket)] == [str(other_user.id)]


async def test_a_storage_down_does_not_fail_a_deletion_already_made(
    db_session, test_user, bucket, monkeypatch
):
    cv = await upload(db_session, test_user)
    monkeypatch.setattr(settings, "s3_bucket", "gone")

    await delete_cv(cv.id, user_id=str(test_user.id), db=db_session)
    await AuthService(db_session).remove_user(str(test_user.id))

    assert await CVRepository(db_session).get_by_id(cv.id) is None


async def test_a_storage_down_is_not_blamed_on_the_cv(db_session, test_user, bucket, monkeypatch):
    cv = await upload(db_session, test_user)
    stored = await CVRepository(db_session).get_by_id(cv.id)
    stored.extracted_text = None
    monkeypatch.setattr(settings, "s3_bucket", "gone")

    with pytest.raises(StorageError):
        await CVService(db_session).resolve_text(test_user.id, cv.id)
    with pytest.raises(StorageError):
        await upload(db_session, test_user)
    assert len(await CVRepository(db_session).list_for_user(test_user.id)) == 1


async def test_a_missing_object_is_not_found(db_session, test_user, bucket):
    cv = await upload(db_session, test_user)
    bucket.delete_object(Bucket=BUCKET, Key=keys(bucket)[0])

    with pytest.raises(NotFoundError):
        await read_cv_file(cv.id, user_id=str(test_user.id), db=db_session)


async def test_a_file_that_is_only_read_is_never_stored(test_user, bucket):
    text = b"Jean Dupont, developpeur Python"
    upload_file = pdf_upload("cv.txt")
    upload_file.file.seek(0)
    upload_file.file.write(text)
    upload_file.file.truncate()
    upload_file.file.seek(0)

    response = await extract_cv(file=upload_file, user_id=str(test_user.id))

    assert response.text == text.decode()
    assert keys(bucket) == []


async def test_the_cvs_on_disk_are_copied_once_and_stay(db_session, test_user, bucket, monkeypatch):
    monkeypatch.setattr(settings, "s3_bucket", "")
    cv = await upload(db_session, test_user)
    monkeypatch.setattr(settings, "s3_bucket", BUCKET)

    first = await move(db_session)
    second = await move(db_session)

    assert first["copied"] >= 1 and second["copied"] == 0
    assert any(key.startswith(f"{test_user.id}/cv/") for key in keys(bucket))
    response = await read_cv_file(cv.id, user_id=str(test_user.id), db=db_session)
    assert response.body == PDF
