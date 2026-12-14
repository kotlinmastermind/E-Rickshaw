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
    # The CI bootstrap and some restored environments create current ORM metadata
    # before replaying Alembic history. In those databases the column already exists.
    bind = op.get_bind()
    existing_columns = {column["name"] for column in sa.inspect(bind).get_columns("ride_routes")}
    if "steps_json" not in existing_columns:
        op.add_column(
            "ride_routes",
            sa.Column("steps_json", sa.Text(), nullable=False, server_default=sa.text("'[]'")),
        )


def downgrade() -> None:
    bind = op.get_bind()
    existing_columns = {column["name"] for column in sa.inspect(bind).get_columns("ride_routes")}
    if "steps_json" in existing_columns:
        op.drop_column("ride_routes", "steps_json")
