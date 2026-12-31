"""
Copies the files from UPLOAD_DIR into the S3 bucket. Nothing is removed from the disk.

Usage, from the root of the API: python -m scripts.move_cvs_to_storage
Run it with the S3 settings in place. It can be run again: what is already there
is left as it is. The API can stay up: a file deleted meanwhile is not copied back.
"""

import asyncio
import sys
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionFactory
from app.models.file import File
from app.services.storage import FileStorage, LocalStorage, get_storage


async def copy(key: str, content_type: str, disk: FileStorage, bucket: FileStorage) -> str:
    """"copied", "already there" or "missing". Raises when the copy differs."""
    try:
        content = await disk.read(key)
    except FileNotFoundError:
        content = None
    try:
        kept = await bucket.read(key)
    except FileNotFoundError:
        kept = None
    if content is None:
        return "already there" if kept is not None else "missing"
    if kept == content:
        return "already there"
    await bucket.save(key, content, content_type)
    if await bucket.read(key) != content:
        raise ValueError("the copy differs from the file")
    return "copied"


async def still_there(db: AsyncSession, file_id: uuid.UUID) -> bool:
    return await db.scalar(select(File.id).where(File.id == file_id)) is not None


async def move(db: AsyncSession) -> dict[str, int]:
    disk, bucket = LocalStorage(Path(settings.upload_dir)), get_storage()
    await bucket.check()
    counts = {"copied": 0, "already there": 0, "missing": 0, "failed": 0, "deleted": 0}
    for file in (await db.execute(select(File).order_by(File.created_at))).scalars():
        key = file.key
        try:
            outcome = await copy(key, file.mime_type, disk, bucket)
        except Exception as exc:
            outcome = "failed"
            print(f"failed: {key}: {exc}")
        # Asked after the copy: a deletion made before this took the file while it was
        # being copied, one made after it will take the object too.
        if not await still_there(db, file.id):
            try:
                await bucket.delete(key)
                outcome = "deleted"
            except Exception as exc:
                outcome = "failed"
                print(f"failed, to remove from the bucket: {key}: {exc}")
        if outcome == "missing":
            print(f"missing: {key}")
        counts[outcome] += 1
    return counts


async def main() -> bool:
    if not settings.s3_bucket:
        sys.exit("S3_BUCKET is not set: there is nowhere to copy the files.")
    async with AsyncSessionFactory() as db:
        counts = await move(db)
    print(", ".join(f"{name}: {count}" for name, count in counts.items()))
    return not (counts["missing"] or counts["failed"])


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
