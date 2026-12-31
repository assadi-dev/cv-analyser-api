"""files: what is known of a stored file leaves cvs

Revision ID: a9d4c2e7f518
Revises: f3c8a1d5b924
Create Date: 2026-12-31 12:00:00.000000+00:00
"""

import logging
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.util import await_only

revision: str = "a9d4c2e7f518"
down_revision: str | None = "f3c8a1d5b924"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")


def timestamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def measure_files() -> None:
    """The size was only kept in KB: the exact one is read from the file."""
    # Generating SQL reads no row.
    if context.is_offline_mode():
        return
    bind = op.get_bind()
    files = bind.execute(sa.text("SELECT id, key FROM files")).all()
    if not files:
        return

    # Imported here: a new database has no file, and needs nothing of the app.
    from app.core.config import settings
    from app.core.exceptions import StorageError
    from app.services.storage import LocalStorage, get_storage

    # The disk first: files stay there until they are moved to a bucket.
    places = [LocalStorage(Path(settings.upload_dir)), get_storage()]
    update = sa.text("UPDATE files SET size = :size WHERE id = :id")
    for file_id, key in files:
        for place in places:
            try:
                content = await_only(place.read(key))
            except (OSError, StorageError):
                continue
            bind.execute(update, {"size": len(content), "id": file_id})
            break
        else:
            # An unreadable file does not stop the migration.
            logger.warning("Size of %s estimated from KB: the file could not be read", key)


def upgrade() -> None:
    op.create_table(
        "files",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column(
            "original_name",
            sa.String(255),
            nullable=False,
            comment="Name of the file as it was sent",
        ),
        sa.Column("size", sa.Integer(), nullable=False, comment="In bytes"),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("extension", sa.String(10), nullable=False),
        sa.Column("key", sa.String(512), nullable=False, comment="Path of the file in the storage"),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("key"),
    )
    op.create_index("ix_files_user_id", "files", ["user_id"])

    # The file of an existing CV takes its id. The name sent is lost when the CV
    # has been renamed since.
    op.execute(
        """
        INSERT INTO files (id, user_id, original_name, size, mime_type, extension, key,
                           created_at, updated_at)
        SELECT id, user_id, name, file_size_kb * 1024, mime_type, extension,
               user_id::text || '/' || key, created_at, updated_at
        FROM cvs
        """
    )
    measure_files()
    op.add_column("cvs", sa.Column("file_id", sa.UUID(), nullable=True))
    op.execute("UPDATE cvs SET file_id = id")
    op.alter_column("cvs", "file_id", nullable=False)
    op.create_foreign_key(
        "cvs_file_id_fkey", "cvs", "files", ["file_id"], ["id"], ondelete="CASCADE"
    )
    op.create_unique_constraint("cvs_file_id_key", "cvs", ["file_id"])
    for column in ("file_size_kb", "extension", "key", "mime_type"):
        op.drop_column("cvs", column)


def downgrade() -> None:
    op.add_column("cvs", sa.Column("file_size_kb", sa.Integer(), nullable=True))
    op.add_column("cvs", sa.Column("extension", sa.String(10), nullable=True))
    op.add_column(
        "cvs", sa.Column("key", sa.String(255), nullable=True, comment="Key to access the file")
    )
    op.add_column("cvs", sa.Column("mime_type", sa.String(100), nullable=True))
    # The old key was inside the folder of the user: the first segment goes.
    op.execute(
        """
        UPDATE cvs
        SET file_size_kb = files.size / 1024, extension = files.extension,
            mime_type = files.mime_type,
            key = substr(files.key, strpos(files.key, '/') + 1)
        FROM files
        WHERE files.id = cvs.file_id
        """
    )
    for column in ("file_size_kb", "extension", "key", "mime_type"):
        op.alter_column("cvs", column, nullable=False)
    op.drop_constraint("cvs_file_id_key", "cvs")
    op.drop_constraint("cvs_file_id_fkey", "cvs")
    op.drop_column("cvs", "file_id")
    op.drop_table("files")
