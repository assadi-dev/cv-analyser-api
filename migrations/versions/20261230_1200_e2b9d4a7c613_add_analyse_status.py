"""analyses.status: running, completed or canceled

Revision ID: e2b9d4a7c613
Revises: d1a5c8f3b920
Create Date: 2026-12-30 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e2b9d4a7c613"
down_revision: str | None = "d1a5c8f3b920"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "analyses",
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="running",
            comment="running | completed | canceled",
        ),
    )
    # Until now, an analysis was inserted with every score at 0 and stayed so
    # when it was interrupted.
    op.execute(
        """
        UPDATE analyses
        SET status = CASE
            WHEN greatest(score_global, score_ats, score_competences, score_experience) > 0
            THEN 'completed'
            ELSE 'canceled'
        END
        """
    )
    op.create_check_constraint(
        "ck_analyses_status", "analyses", "status IN ('running', 'completed', 'canceled')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_analyses_status", "analyses")
    op.drop_column("analyses", "status")
