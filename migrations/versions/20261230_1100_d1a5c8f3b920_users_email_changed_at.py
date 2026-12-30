"""users.email_changed_at: the time to confirm starts again with a new address

Revision ID: d1a5c8f3b920
Revises: c4f7a9d13e58
Create Date: 2026-12-30 11:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1a5c8f3b920"
down_revision: str | None = "c4f7a9d13e58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "email_changed_at",
            sa.DateTime(timezone=True),
            nullable=True,
            comment="Set when a confirmed address is replaced: the time to confirm starts again",
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "email_changed_at")
