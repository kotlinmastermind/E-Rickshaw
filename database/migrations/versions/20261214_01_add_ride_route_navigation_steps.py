"""Persist turn-by-turn maneuvers with the selected ride route.

Revision ID: 20261214_01
Revises: 20261212_05
"""
from alembic import op
import sqlalchemy as sa

revision = "20261214_01"
down_revision = "20261212_05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ride_routes",
        sa.Column("steps_json", sa.Text(), nullable=False, server_default=sa.text("'[]'")),
    )


def downgrade() -> None:
    op.drop_column("ride_routes", "steps_json")
