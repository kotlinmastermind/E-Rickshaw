"""Persist immutable district route fare breakdowns for estimates and rides.

Revision ID: 20261211_01
Revises: 20261210_01
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_01"
down_revision = "20261210_01"
branch_labels = None
depends_on = None


def _add_column_if_missing(table_name: str, column: sa.Column) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in set(inspector.get_table_names()):
        return
    columns = {item["name"] for item in inspector.get_columns(table_name)}
    if column.name not in columns:
        with op.batch_alter_table(table_name) as batch:
            batch.add_column(column)


def upgrade() -> None:
    _add_column_if_missing(
        "fare_estimates",
        sa.Column("route_fare_breakdown_json", sa.Text(), nullable=True),
    )
    _add_column_if_missing(
        "rides",
        sa.Column("route_fare_breakdown_json", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name in ("rides", "fare_estimates"):
        if table_name not in set(inspector.get_table_names()):
            continue
        columns = {item["name"] for item in inspector.get_columns(table_name)}
        if "route_fare_breakdown_json" in columns:
            with op.batch_alter_table(table_name) as batch:
                batch.drop_column("route_fare_breakdown_json")
