"""add token counts to chat_messages

Revision ID: b4e8f21c7a90
Revises: a7c1d94e2b58
Create Date: 2026-12-10 13:30:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b4e8f21c7a90'
down_revision: Union[str, None] = 'a7c1d94e2b58'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # NOT NULL with a server default of 0: every message written before these
    # columns existed, and every user message, simply has nothing generated.
    op.add_column(
        'chat_messages',
        sa.Column(
            'output_tokens', sa.Integer(), nullable=False, server_default='0',
            comment='Tokens the model generated for this message (0 for a user message)',
        ),
    )
    op.add_column(
        'chat_messages',
        sa.Column(
            'reasoning_tokens', sa.Integer(), nullable=False, server_default='0',
            comment='Of output_tokens, those spent thinking, when the provider splits them out',
        ),
    )


def downgrade() -> None:
    op.drop_column('chat_messages', 'reasoning_tokens')
    op.drop_column('chat_messages', 'output_tokens')
