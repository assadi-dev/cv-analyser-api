"""favorite job boards: a table in place of job_boards.is_favorite

Revision ID: a3c8e5f17b90
Revises: e7b4c9a2d135
Create Date: 2026-12-29 15:00:00.000000+00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'a3c8e5f17b90'
down_revision: str | None = 'e7b4c9a2d135'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'favorite_job_boards',
        sa.Column('user_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('job_board_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('job_boards.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_favorite_job_boards_job_board_id', 'favorite_job_boards', ['job_board_id'])
    op.execute('INSERT INTO favorite_job_boards (user_id, job_board_id) '
               'SELECT user_id, id FROM job_boards WHERE is_favorite')
    op.drop_column('job_boards', 'is_favorite')


def downgrade() -> None:
    op.add_column('job_boards', sa.Column('is_favorite', sa.Boolean(), nullable=False, server_default=sa.false(),
                                          comment='Listed first when a candidature is added'))
    op.execute('UPDATE job_boards SET is_favorite = true '
               'WHERE id IN (SELECT job_board_id FROM favorite_job_boards)')
    op.drop_table('favorite_job_boards')
