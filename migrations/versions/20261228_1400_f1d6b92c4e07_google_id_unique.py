"""users: one account per Google account

Revision ID: f1d6b92c4e07
Revises: c2f8a41e6d90
Create Date: 2026-12-28 14:00:00.000000+00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'f1d6b92c4e07'
down_revision: str | None = 'c2f8a41e6d90'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROVIDER_COMMENT = 'How the account was created: email | google'
OLD_PROVIDER_COMMENT = 'Authentication provider: email | google | linkedin'
ID_COMMENT = 'Id of the linked Google account; an account with a password may have one too'


def upgrade() -> None:
    op.alter_column('users', 'auth_provider', existing_type=sa.String(50), existing_nullable=False,
                    comment=PROVIDER_COMMENT, existing_comment=OLD_PROVIDER_COMMENT)
    op.alter_column('users', 'auth_provider_id', existing_type=sa.String(255),
                    existing_nullable=True, comment=ID_COMMENT)
    op.create_unique_constraint('users_auth_provider_id_key', 'users', ['auth_provider_id'])


def downgrade() -> None:
    op.drop_constraint('users_auth_provider_id_key', 'users', type_='unique')
    op.alter_column('users', 'auth_provider_id', existing_type=sa.String(255),
                    existing_nullable=True, comment=None, existing_comment=ID_COMMENT)
    op.alter_column('users', 'auth_provider', existing_type=sa.String(50), existing_nullable=False,
                    comment=OLD_PROVIDER_COMMENT, existing_comment=PROVIDER_COMMENT)
