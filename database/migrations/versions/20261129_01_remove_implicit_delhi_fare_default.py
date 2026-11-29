"""Remove the implicit Delhi default from city-scoped fare rules.

Revision ID: 20261129_01
Revises: 20261128_01
Create Date: 2026-11-29
"""
from alembic import op
import sqlalchemy as sa

revision = "20261129_01"
down_revision = "20261128_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return
    if "fare_rules" not in sa.inspect(bind).get_table_names():
        return

    columns = {column["name"]: column for column in sa.inspect(bind).get_columns("fare_rules")}
    city_code = columns.get("city_code")
    if city_code and city_code.get("default") is not None:
        op.alter_column(
            "fare_rules",
            "city_code",
            existing_type=sa.String(length=32),
            existing_nullable=True,
            server_default=None,
        )


def downgrade() -> None:
    bind = op.get_bind()
    # SQLite cannot ALTER COLUMN to restore a server default.
    if bind.dialect.name == "sqlite":
        return
    if "fare_rules" not in sa.inspect(bind).get_table_names():
        return

    columns = {column["name"]: column for column in sa.inspect(bind).get_columns("fare_rules")}
    city_code = columns.get("city_code")
    if city_code and city_code.get("default") is None:
        op.alter_column(
            "fare_rules",
            "city_code",
            existing_type=sa.String(length=32),
            existing_nullable=True,
            server_default="DELHI_NCR",
        )
