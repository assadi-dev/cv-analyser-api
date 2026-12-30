"""job boards: a table per user, candidatures point at it

Revision ID: e7b4c9a2d135
Revises: f1d6b92c4e07
Create Date: 2026-12-29 09:00:00.000000+00:00

The platform names already typed become rows of `job_boards`, so nothing is lost.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'e7b4c9a2d135'
down_revision: str | None = 'f1d6b92c4e07'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Written here, not imported: a migration keeps meaning what it meant when it ran.
DEFAULTS = ('LinkedIn', 'Indeed', 'France Travail', 'Collective',
            'Welcome to the Jungle', 'Monster', 'JobTeaser', 'Autre')


def upgrade() -> None:
    op.create_table(
        'job_boards',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('user_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('logo', sa.Text(), nullable=True, comment='Web address of an image'),
        sa.Column('is_favorite', sa.Boolean(), nullable=False, server_default=sa.false(),
                  comment='Listed first when a candidature is added'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('ix_job_boards_user_id', 'job_boards', ['user_id'])
    op.create_index('uq_job_boards_user_name', 'job_boards', ['user_id', sa.text('lower(name)')], unique=True)

    insert_default = sa.text(
        'INSERT INTO job_boards (id, user_id, name) SELECT gen_random_uuid(), id, :name FROM users'
    )
    for name in DEFAULTS:
        op.execute(insert_default.bindparams(name=name))

    # Names of candidatures that are not in the default list.
    op.execute("""
        INSERT INTO job_boards (id, user_id, name)
        SELECT gen_random_uuid(), c.user_id, min(btrim(c.source_platform))
        FROM candidatures c
        WHERE btrim(c.source_platform) <> ''
          AND NOT EXISTS (
              SELECT 1 FROM job_boards b
              WHERE b.user_id = c.user_id AND lower(b.name) = lower(btrim(c.source_platform))
          )
        GROUP BY c.user_id, lower(btrim(c.source_platform))
    """)

    op.add_column('candidatures', sa.Column(
        'job_board_id', postgresql.UUID(as_uuid=True), nullable=True,
        comment='Where the offer was found, when known'))
    op.create_foreign_key('candidatures_job_board_id_fkey', 'candidatures', 'job_boards',
                          ['job_board_id'], ['id'], ondelete='SET NULL')
    op.create_index('ix_candidatures_job_board_id', 'candidatures', ['job_board_id'])
    op.execute("""
        UPDATE candidatures c SET job_board_id = b.id
        FROM job_boards b
        WHERE b.user_id = c.user_id AND lower(b.name) = lower(btrim(c.source_platform))
    """)
    op.drop_column('candidatures', 'source_platform')
    op.alter_column('candidatures', 'source_name', existing_type=sa.String(255), existing_nullable=True,
                    comment='Job offer display name on the job board',
                    existing_comment='Job offer display name on the platform')


def downgrade() -> None:
    op.alter_column('candidatures', 'source_name', existing_type=sa.String(255), existing_nullable=True,
                    comment='Job offer display name on the platform',
                    existing_comment='Job offer display name on the job board')
    op.add_column('candidatures', sa.Column(
        'source_platform', sa.String(100), nullable=True, comment='e.g. LinkedIn, Indeed, WTTJ'))
    op.execute("""
        UPDATE candidatures c SET source_platform = b.name
        FROM job_boards b WHERE b.id = c.job_board_id
    """)
    op.drop_index('ix_candidatures_job_board_id', table_name='candidatures')
    op.drop_constraint('candidatures_job_board_id_fkey', 'candidatures', type_='foreignkey')
    op.drop_column('candidatures', 'job_board_id')
    op.drop_table('job_boards')
