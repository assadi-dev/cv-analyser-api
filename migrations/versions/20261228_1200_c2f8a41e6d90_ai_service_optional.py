"""preferences: no AI service until one is chosen, welcome_seen

Revision ID: c2f8a41e6d90
Revises: b7e3d15f9a42
Create Date: 2026-12-28 12:00:00.000000+00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'c2f8a41e6d90'
down_revision: str | None = 'b7e3d15f9a42'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_COMMENT = 'The user chose an AI service; false while the default one was never confirmed'
NEW_COMMENT = 'The AI service chosen has all it needs: a model, and a key when it takes one'


def upgrade() -> None:
    op.alter_column('preferences', 'ai_provider', existing_type=sa.String(50), nullable=True)
    op.alter_column('preferences', 'ai_model', existing_type=sa.String(100), nullable=True)
    op.alter_column('preferences', 'ai_configured', existing_type=sa.Boolean(),
                    existing_nullable=False, comment=NEW_COMMENT, existing_comment=OLD_COMMENT)
    op.add_column(
        'preferences',
        sa.Column('welcome_seen', sa.Boolean(), nullable=False, server_default=sa.false(),
                  comment='The welcome window of the dashboard was completed or skipped'),
    )
    # The service given to every new account, that nobody confirmed.
    op.execute("""
        UPDATE preferences SET ai_provider = NULL, ai_model = NULL, ai_base_url = NULL
        WHERE NOT ai_configured
    """)
    # Chosen, but unusable: the service stays, to be completed.
    op.execute("""
        UPDATE preferences SET ai_configured = false
        WHERE ai_provider NOT IN ('ollama', 'custom') AND ai_api_key_encrypted IS NULL
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE preferences SET ai_base_url = 'http://localhost:11434' WHERE ai_provider IS NULL
    """)
    op.execute("""
        UPDATE preferences SET ai_provider = COALESCE(ai_provider, 'ollama'),
                               ai_model = COALESCE(ai_model, 'gemma4:latest')
    """)
    op.drop_column('preferences', 'welcome_seen')
    op.alter_column('preferences', 'ai_configured', existing_type=sa.Boolean(),
                    existing_nullable=False, comment=OLD_COMMENT, existing_comment=NEW_COMMENT)
    op.alter_column('preferences', 'ai_model', existing_type=sa.String(100), nullable=False)
    op.alter_column('preferences', 'ai_provider', existing_type=sa.String(50), nullable=False)
