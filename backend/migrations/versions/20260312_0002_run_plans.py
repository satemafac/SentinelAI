"""add run planning columns

Revision ID: 20260312_0002
Revises: 20260312_0001
Create Date: 2026-03-12 00:20:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "20260312_0002"
down_revision = "20260312_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("planner_provider", sa.String(length=32), nullable=True))
    op.add_column("runs", sa.Column("planner_model", sa.String(length=128), nullable=True))
    op.add_column("runs", sa.Column("execution_plan", sa.JSON(), nullable=True))
    op.add_column("runs", sa.Column("plan_generated_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "plan_generated_at")
    op.drop_column("runs", "execution_plan")
    op.drop_column("runs", "planner_model")
    op.drop_column("runs", "planner_provider")
