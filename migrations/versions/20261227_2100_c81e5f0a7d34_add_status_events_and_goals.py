"""add candidature_status_events and goals, preferences.ai_configured

Revision ID: c81e5f0a7d34
Revises: b4e8f21c7a90
Create Date: 2026-12-27 21:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'c81e5f0a7d34'
down_revision: Union[str, None] = 'b4e8f21c7a90'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        'candidature_status_events',
        *_base_columns(),
        sa.Column('candidature_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('candidatures.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('status', sa.String(50), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_candidature_status_events_candidature_id', 'candidature_status_events', ['candidature_id'])
    op.create_index('ix_candidature_status_events_user_id', 'candidature_status_events', ['user_id'])

    # What happened before this table is lost. The best guess for the existing
    # rows: sent the day they were added, in their current status since the last
    # change. Without it the dashboard would start from zero.
    op.execute("""
        INSERT INTO candidature_status_events (id, candidature_id, user_id, status, occurred_at)
        SELECT gen_random_uuid(), id, user_id,
               CASE WHEN status = 'to_send' THEN 'to_send' ELSE 'sent' END, created_at
        FROM candidatures
    """)
    op.execute("""
        INSERT INTO candidature_status_events (id, candidature_id, user_id, status, occurred_at)
        SELECT gen_random_uuid(), id, user_id, status, GREATEST(updated_at, created_at + interval '1 second')
        FROM candidatures
        WHERE status NOT IN ('to_send', 'sent')
    """)

    op.create_table(
        'goals',
        *_base_columns(),
        sa.Column('user_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, unique=True),
        sa.Column('applications_target', sa.Integer(), nullable=False, comment='Applications to send per period'),
        sa.Column('period', sa.String(10), nullable=False, comment='week | month'),
        sa.Column('score_target', sa.Integer(), nullable=False, comment='Global score, 50-100'),
        sa.Column('duration_months', sa.Integer(), nullable=True, comment='1 | 2 | 3, or null without a deadline'),
        sa.Column('deadline', sa.Date(), nullable=True),
    )

    op.add_column(
        'preferences',
        sa.Column('ai_configured', sa.Boolean(), nullable=False, server_default=sa.false(),
                  comment='The user chose an AI service; false while the default one was never confirmed'),
    )
    # Every new user is given Ollama: only a key, another service or an analysis
    # shows that somebody chose.
    op.execute("""
        UPDATE preferences SET ai_configured = true
        WHERE ai_api_key_encrypted IS NOT NULL
           OR ai_provider <> 'ollama'
           OR EXISTS (SELECT 1 FROM analyses WHERE analyses.user_id = preferences.user_id AND analyses.score_global > 0)
    """)


def downgrade() -> None:
    op.drop_column('preferences', 'ai_configured')
    op.drop_table('goals')
    op.drop_table('candidature_status_events')
