"""Where the uploaded files are kept: one contract, whatever the place."""

from typing import Protocol


class FileStorage(Protocol):
    """
    Files under keys such as "<user id>/cv/<name>.pdf".

    A missing file raises FileNotFoundError. A storage that cannot be used
    raises StorageError (S3) or OSError (disk).
    """

    async def save(self, key: str, content: bytes, content_type: str) -> None: ...

    async def read(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None:
        """Deleting a file that is not there is not an error."""

    async def delete_prefix(self, prefix: str) -> None:
        """Deletes every file of a folder: `prefix` ends with "/"."""

    async def check(self) -> None:
        """Raises when the storage cannot be used."""


def require_folder(prefix: str) -> None:
    """An empty prefix would delete everything, "<id>" without "/" the neighbours."""
    if not prefix.strip("/") or not prefix.endswith("/"):
        raise ValueError(f"Not a folder: {prefix!r}")
