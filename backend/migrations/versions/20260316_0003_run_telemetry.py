"""add run telemetry summary column

Revision ID: 20260316_0003
Revises: 20260312_0002
Create Date: 2026-03-16 02:30:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "20260316_0003"
down_revision = "20260312_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("telemetry_summary", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "telemetry_summary")
