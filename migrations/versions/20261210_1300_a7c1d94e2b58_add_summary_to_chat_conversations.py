"""add summary to chat_conversations

Revision ID: a7c1d94e2b58
Revises: 3e600b8ca1eb
Create Date: 2026-12-10 13:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = 'a7c1d94e2b58'
down_revision: Union[str, None] = '3e600b8ca1eb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Both nullable, no default: a thread that was never compacted has neither,
    # and that is exactly how every existing thread starts.
    op.add_column(
        'chat_conversations',
        sa.Column(
            'summary', postgresql.JSON(astext_type=sa.Text()), nullable=True,
            comment='Structured recap of the messages up to summarized_up_to_seq',
        ),
    )
    op.add_column(
        'chat_conversations',
        sa.Column(
            'summarized_up_to_seq', sa.Integer(), nullable=True,
            comment='Last message seq the summary covers; later ones are sent verbatim',
        ),
    )


def downgrade() -> None:
    op.drop_column('chat_conversations', 'summarized_up_to_seq')
    op.drop_column('chat_conversations', 'summary')
