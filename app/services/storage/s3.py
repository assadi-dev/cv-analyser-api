"""Files in an S3-compatible bucket. The bucket stays private: only the API reads it."""

import asyncio
from collections.abc import Callable
from functools import lru_cache
from typing import Any, TypeVar

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.exceptions import StorageError
from app.core.logging import get_logger
from app.services.storage.base import require_folder
from app.services.storage.local import LocalStorage

logger = get_logger(__name__)

Result = TypeVar("Result")


@lru_cache(maxsize=4)
def s3_client(endpoint: str, region: str, access_key: str, secret_key: str) -> Any:
    """One client per setup: it is thread-safe, and slow to build."""
    try:
        return boto3.session.Session().client(
            "s3",
            endpoint_url=endpoint or None,
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(
                connect_timeout=5,
                read_timeout=30,
                retries={"total_max_attempts": 3, "mode": "standard"},
                # A self-hosted server has no "<bucket>.<host>" name: the bucket goes in the path.
                s3={"addressing_style": "path" if endpoint else "auto"},
            ),
        )
    except (BotoCoreError, ValueError) as exc:
        # A region or an address boto3 refuses.
        logger.error("S3 settings refused", exc_info=exc)
        raise StorageError() from exc


class S3Storage:
    def __init__(self, client: Any, bucket: str, leftovers: LocalStorage | None = None) -> None:
        """
        `leftovers` is the disk the files were on before the bucket. Nothing is read
        from it or written to it, but what is deleted is deleted there too.
        """
        self.client = client
        self.bucket = bucket
        self.leftovers = leftovers

    async def save(self, key: str, content: bytes, content_type: str) -> None:
        # No ACL: the object is as private as the bucket.
        await self._run(
            lambda: self.client.put_object(
                Bucket=self.bucket, Key=key, Body=content, ContentType=content_type
            )
        )

    async def read(self, key: str) -> bytes:
        return await self._run(
            lambda: self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        )

    async def delete(self, key: str) -> None:
        try:
            await self._run(lambda: self.client.delete_object(Bucket=self.bucket, Key=key))
        finally:
            # Even when the bucket fails.
            if self.leftovers:
                await self.leftovers.delete(key)

    async def delete_prefix(self, prefix: str) -> None:
        require_folder(prefix)
        try:
            await self._run(lambda: self._delete_all(prefix))
        finally:
            if self.leftovers:
                await self.leftovers.delete_prefix(prefix)

    async def check(self) -> None:
        await self._run(lambda: self.client.list_objects_v2(Bucket=self.bucket, MaxKeys=1))

    def _delete_all(self, prefix: str) -> None:
        # A page holds 1000 keys at most, which is also what one deletion takes.
        pages = self.client.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=prefix
        )
        for page in pages:
            keys = [{"Key": item["Key"]} for item in page.get("Contents", [])]
            if not keys:
                continue
            result = self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": keys})
            # A refused deletion comes back in the answer, not as an error.
            if result.get("Errors"):
                logger.error("S3 objects not deleted", extra={"errors": result["Errors"][:5]})
                raise StorageError()

    async def _run(self, call: Callable[[], Result]) -> Result:
        """boto3 blocks: kept off the event loop, its errors turned into ours."""
        try:
            return await asyncio.to_thread(call)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "NoSuchKey":
                raise FileNotFoundError("No such object") from exc
            logger.error("S3 request refused", exc_info=exc, extra={"bucket": self.bucket})
            raise StorageError() from exc
        except BotoCoreError as exc:
            logger.error("S3 unreachable", exc_info=exc, extra={"bucket": self.bucket})
            raise StorageError() from exc
