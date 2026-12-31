"""
How the files are named: "<user id>/<folder>/<name>", whatever they are.

Everything of an account is under its own folder, so removing it takes every kind
of file with it, including those added later.
"""

from uuid import UUID


def user_key(user_id: str | UUID, path: str) -> str:
    """`path` is inside the user's folder, such as "cv/<name>.pdf"."""
    return f"{user_id}/{path}"


def user_folder(user_id: str | UUID, folder: str = "") -> str:
    """The prefix of one folder of a user, or of all their files."""
    return f"{user_id}/{folder}/" if folder else f"{user_id}/"
