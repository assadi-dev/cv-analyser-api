"""
Where every file goes in the storage, on disk as in the bucket.

Everything of an account is under its own folder, so removing it takes every kind
of file with it, including those added later.
"""

from uuid import UUID

# The full key of a file, as `files.key` keeps it: "<user id>/cv/<name>.pdf".
FILE_KEY = "{user_id}/{folder}/{filename}"
# The prefixes: everything of a user, or one of their folders.
USER_FOLDER = "{user_id}/"


def file_key(user_id: str | UUID, folder: str, filename: str) -> str:
    return FILE_KEY.format(user_id=user_id, folder=folder, filename=filename)


def user_folder(user_id: str | UUID, folder: str = "") -> str:
    root = USER_FOLDER.format(user_id=user_id)
    return f"{root}{folder}/" if folder else root
