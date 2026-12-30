"""chat_messages.is_cancelled: the user stopped the answer

Revision ID: f3c8a1d5b924
Revises: e2b9d4a7c613
Create Date: 2026-12-30 13:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3c8a1d5b924"
down_revision: str | None = "e2b9d4a7c613"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column(
            "is_cancelled",
            sa.Boolean(),
            nullable=False,
            server_default="false",
            comment="True when the user stopped the answer: on the cut answer, or on the question",
        ),
    )


def downgrade() -> None:
    op.drop_column("chat_messages", "is_cancelled")
