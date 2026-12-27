"""contract_type and work_mode become optional on candidatures

Revision ID: d5f2a9b3c610
Revises: c81e5f0a7d34
Create Date: 2026-12-27 23:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd5f2a9b3c610'
down_revision: Union[str, None] = 'c81e5f0a7d34'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column('candidatures', 'contract_type', existing_type=sa.String(50), nullable=True)
    op.alter_column('candidatures', 'work_mode', existing_type=sa.String(50), nullable=True)


def downgrade() -> None:
    # The defaults these columns had before.
    op.execute("UPDATE candidatures SET contract_type = 'CDI' WHERE contract_type IS NULL")
    op.execute("UPDATE candidatures SET work_mode = 'hybrid' WHERE work_mode IS NULL")
    op.alter_column('candidatures', 'contract_type', existing_type=sa.String(50), nullable=False)
    op.alter_column('candidatures', 'work_mode', existing_type=sa.String(50), nullable=False)
