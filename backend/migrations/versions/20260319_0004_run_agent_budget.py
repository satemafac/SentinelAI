"""store browser-agent decision budget on runs

Revision ID: 20260319_0004
Revises: 20260316_0003
Create Date: 2026-03-19 00:00:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "20260319_0004"
down_revision = "20260316_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("max_agent_steps", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "max_agent_steps")
