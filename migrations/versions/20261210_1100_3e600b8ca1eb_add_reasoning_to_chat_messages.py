"""add reasoning to chat_messages

Revision ID: 3e600b8ca1eb
Revises: e5a97b13c8d4
Create Date: 2026-12-10 11:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '3e600b8ca1eb'
down_revision: Union[str, None] = 'e5a97b13c8d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable, no default: messages written before this column exists, and
    # answers from models that do not expose their thinking, have none.
    op.add_column(
        'chat_messages',
        sa.Column(
            'reasoning', sa.Text(), nullable=True,
            comment='What the model thought before answering, when it exposes it',
        ),
    )


def downgrade() -> None:
    op.drop_column('chat_messages', 'reasoning')
