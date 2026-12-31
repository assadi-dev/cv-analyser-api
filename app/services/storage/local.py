"""Files on the disk of the server, under UPLOAD_DIR."""

import asyncio
import shutil
from pathlib import Path

from app.services.storage.base import require_folder


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root

    async def save(self, key: str, content: bytes, content_type: str) -> None:
        await asyncio.to_thread(self._write, self.root / key, content)

    async def read(self, key: str) -> bytes:
        return await asyncio.to_thread((self.root / key).read_bytes)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread((self.root / key).unlink, missing_ok=True)

    async def delete_prefix(self, prefix: str) -> None:
        require_folder(prefix)
        folder = self.root / prefix
        if folder.exists():
            await asyncio.to_thread(shutil.rmtree, folder)

    async def check(self) -> None:
        await asyncio.to_thread(self.root.mkdir, parents=True, exist_ok=True)

    @staticmethod
    def _write(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
