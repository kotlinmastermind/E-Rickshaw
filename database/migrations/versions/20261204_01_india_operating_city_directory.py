"""Add Indian state/UT association to the operating-city directory.

Revision ID: 20261204_01
Revises: 20261202_01
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa

revision = "20261204_01"
down_revision = "20261202_01"
branch_labels = None
depends_on = None


def _index_names(bind) -> set[str]:
    """Read index names without relying on SQLite's expression-index reflection."""
    inspector = sa.inspect(bind)
    names = {index["name"] for index in inspector.get_indexes("multi_city_operating_configs")}
    if bind.dialect.name == "sqlite":
        names.update(bind.execute(sa.text(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = :table_name"
        ), {"table_name": "multi_city_operating_configs"}).scalars())
    return names


def upgrade() -> None:
    bind = op.get_bind()
    if "multi_city_operating_configs" not in sa.inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in sa.inspect(bind).get_columns("multi_city_operating_configs")}
    if "state_code" not in columns:
        op.add_column(
            "multi_city_operating_configs",
            sa.Column("state_code", sa.String(length=8), nullable=True),
        )
    indexes = _index_names(bind)
    if "ix_multi_city_operating_configs_state_code" not in indexes:
        op.create_index(
            "ix_multi_city_operating_configs_state_code",
            "multi_city_operating_configs",
            ["state_code"],
        )
    if "ix_multi_city_operating_configs_city_code_unique" not in indexes:
        op.create_index(
            "ix_multi_city_operating_configs_city_code_unique",
            "multi_city_operating_configs",
            [sa.text("lower(city_code)")],
            unique=True,
            postgresql_where=sa.text("city_code IS NOT NULL"),
            sqlite_where=sa.text("city_code IS NOT NULL"),
        )
    bind.execute(sa.text("""
        UPDATE multi_city_operating_configs
        SET state_code = CASE upper(city_code)
            WHEN 'PATNA' THEN 'BR'
            WHEN 'MUMBAI' THEN 'MH'
            WHEN 'LUCKNOW' THEN 'UP'
            WHEN 'BENGALURU' THEN 'KA'
            ELSE state_code
        END
        WHERE state_code IS NULL
          AND upper(city_code) IN ('PATNA', 'MUMBAI', 'LUCKNOW', 'BENGALURU')
    """))


def downgrade() -> None:
    bind = op.get_bind()
    if "multi_city_operating_configs" not in sa.inspect(bind).get_table_names():
        return
    indexes = _index_names(bind)
    if "ix_multi_city_operating_configs_city_code_unique" in indexes:
        op.drop_index("ix_multi_city_operating_configs_city_code_unique", table_name="multi_city_operating_configs")
    if "ix_multi_city_operating_configs_state_code" in indexes:
        op.drop_index("ix_multi_city_operating_configs_state_code", table_name="multi_city_operating_configs")
    columns = {column["name"] for column in sa.inspect(bind).get_columns("multi_city_operating_configs")}
    if "state_code" in columns:
        op.drop_column("multi_city_operating_configs", "state_code")
