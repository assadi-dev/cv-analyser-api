"""The storage chosen by the environment: S3 when S3_BUCKET is set, the disk otherwise."""

from pathlib import Path

from app.core.config import settings
from app.services.storage.base import FileStorage
from app.services.storage.local import LocalStorage
from app.services.storage.s3 import S3Storage, s3_client

__all__ = ["FileStorage", "LocalStorage", "S3Storage", "get_storage"]


def get_storage() -> FileStorage:
    disk = LocalStorage(Path(settings.upload_dir))
    if not settings.s3_bucket:
        return disk
    client = s3_client(
        settings.s3_endpoint,
        settings.s3_region,
        settings.s3_access_key,
        settings.s3_secret_key.get_secret_value(),
    )
    return S3Storage(client, settings.s3_bucket, leftovers=disk)
