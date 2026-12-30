"""drop auth_sessions.client, which nothing reads

Revision ID: b7e3d15f9a42
Revises: a94c0e6d1b27
Create Date: 2026-12-28 10:00:00.000000+00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'b7e3d15f9a42'
down_revision: str | None = 'a94c0e6d1b27'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column('auth_sessions', 'client')


def downgrade() -> None:
    op.add_column(
        'auth_sessions',
        sa.Column('client', sa.String(50), nullable=False, server_default='matchcv-web',
                  comment='matchcv-web | matchcv-mobile'),
    )
    op.alter_column('auth_sessions', 'client', server_default=None)
