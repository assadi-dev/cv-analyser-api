"""The two storages keep the same promises: the S3 one is played by moto."""

import pytest
from moto import mock_aws

from app.core.config import Settings, settings
from app.core.exceptions import StorageError
from app.services.storage import LocalStorage, S3Storage, get_storage
from app.services.storage.s3 import s3_client

BUCKET = "test-bucket"


def fake_client():
    return s3_client("", "us-east-1", "test", "test")


@pytest.fixture(params=["disk", "s3"])
def storage(request, tmp_path):
    if request.param == "disk":
        yield LocalStorage(tmp_path)
        return
    with mock_aws():
        fake_client().create_bucket(Bucket=BUCKET)
        yield S3Storage(fake_client(), BUCKET)


async def test_what_is_saved_is_read_back(storage):
    await storage.save("u1/cv/a.pdf", b"one", "application/pdf")
    await storage.save("u1/cv/a.pdf", b"two", "application/pdf")

    assert await storage.read("u1/cv/a.pdf") == b"two"


async def test_a_missing_file_is_said_the_same_way(storage):
    with pytest.raises(FileNotFoundError):
        await storage.read("u1/cv/nothing.pdf")


async def test_deleting_twice_is_fine(storage):
    await storage.save("u1/cv/a.pdf", b"one", "application/pdf")

    await storage.delete("u1/cv/a.pdf")
    await storage.delete("u1/cv/a.pdf")

    with pytest.raises(FileNotFoundError):
        await storage.read("u1/cv/a.pdf")


async def test_a_folder_goes_without_its_neighbours(storage):
    for key in ("u1/cv/a.pdf", "u1/cv/b.pdf", "u10/cv/c.pdf"):
        await storage.save(key, b"x", "application/pdf")

    await storage.delete_prefix("u1/")

    for key in ("u1/cv/a.pdf", "u1/cv/b.pdf"):
        with pytest.raises(FileNotFoundError):
            await storage.read(key)
    assert await storage.read("u10/cv/c.pdf") == b"x"


@pytest.mark.parametrize("prefix", ["", "/", "u1"])
async def test_only_a_folder_can_be_emptied(storage, prefix):
    with pytest.raises(ValueError):
        await storage.delete_prefix(prefix)


async def test_a_folder_larger_than_a_page_is_emptied():
    with mock_aws():
        client = fake_client()
        client.create_bucket(Bucket=BUCKET)
        for index in range(1001):
            client.put_object(Bucket=BUCKET, Key=f"u1/{index}", Body=b"x")

        await S3Storage(client, BUCKET).delete_prefix("u1/")

        assert client.list_objects_v2(Bucket=BUCKET)["KeyCount"] == 0


async def test_a_bucket_that_cannot_be_used_is_a_storage_error():
    with mock_aws(), pytest.raises(StorageError):
        await S3Storage(fake_client(), "no-such-bucket").check()


def test_the_environment_chooses_the_storage(monkeypatch):
    assert isinstance(get_storage(), LocalStorage)
    monkeypatch.setattr(settings, "s3_bucket", BUCKET)
    assert isinstance(get_storage(), S3Storage)


@pytest.mark.parametrize("missing", ["s3_bucket", "s3_access_key", "s3_secret_key"])
def test_a_half_filled_setup_is_refused(missing):
    values = {"s3_bucket": "b", "s3_access_key": "a", "s3_secret_key": "s", missing: ""}
    with pytest.raises(ValueError, match="go together"):
        Settings(**values)


@pytest.mark.parametrize("name, value", [("s3_region", "not a region"), ("s3_endpoint", "http://a b")])
def test_a_setting_boto_refuses_is_a_storage_error(monkeypatch, name, value):
    monkeypatch.setattr(settings, "s3_bucket", BUCKET)
    monkeypatch.setattr(settings, name, value)

    with pytest.raises(StorageError):
        get_storage()
