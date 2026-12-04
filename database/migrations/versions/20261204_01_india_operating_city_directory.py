"""Add Indian state/UT association to the operating-city directory.

Revision ID: 20261204_01
Revises: 20261202_01
Create Date: 2026-12-04
"""
import json

from alembic import op
import sqlalchemy as sa

revision = "20261204_01"
down_revision = "20261202_01"
branch_labels = None
depends_on = None

OWNERSHIP_TABLE = "_alembic_migration_ownership"
TABLE_NAME = "multi_city_operating_configs"
STATE_INDEX = "ix_multi_city_operating_configs_state_code"
CITY_UNIQUE_INDEX = "ix_multi_city_operating_configs_city_code_unique"


def _index_names(bind) -> set[str]:
    """Read index names without relying on SQLite's expression-index reflection."""
    if bind.dialect.name == "sqlite":
        return set(bind.execute(sa.text(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = :table_name"
        ), {"table_name": TABLE_NAME}).scalars())
    return {
        index["name"]
        for index in sa.inspect(bind).get_indexes(TABLE_NAME)
        if index.get("name")
    }


def _persist_ownership(bind, ownership: dict[str, bool]) -> None:
    if OWNERSHIP_TABLE not in set(sa.inspect(bind).get_table_names()):
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(length=128), primary_key=True),
            sa.Column("ownership_json", sa.Text(), nullable=False),
        )
    payload = json.dumps(ownership, sort_keys=True)
    updated = bind.execute(
        sa.text(f"UPDATE {OWNERSHIP_TABLE} SET ownership_json = :payload WHERE revision = :revision"),
        {"revision": revision, "payload": payload},
    ).rowcount
    if not updated:
        bind.execute(
            sa.text(f"INSERT INTO {OWNERSHIP_TABLE} (revision, ownership_json) VALUES (:revision, :payload)"),
            {"revision": revision, "payload": payload},
        )


def _load_ownership(bind) -> dict[str, bool]:
    if OWNERSHIP_TABLE not in set(sa.inspect(bind).get_table_names()):
        return {}
    raw = bind.execute(
        sa.text(f"SELECT ownership_json FROM {OWNERSHIP_TABLE} WHERE revision = :revision"),
        {"revision": revision},
    ).scalar_one_or_none()
    if not raw:
        return {}
    data = json.loads(raw)
    return {str(key): bool(value) for key, value in data.items()} if isinstance(data, dict) else {}


def _cleanup_ownership(bind, ownership: dict[str, bool]) -> None:
    if OWNERSHIP_TABLE not in set(sa.inspect(bind).get_table_names()):
        return

    created_ownership_table = ownership.get("created_ownership_table", False)

    if created_ownership_table:
        other_revisions = bind.execute(
            sa.text(
                f"SELECT COUNT(*) FROM {OWNERSHIP_TABLE} "
                "WHERE revision != :revision"
            ),
            {"revision": revision},
        ).scalar_one()

        # Keep this revision's ownership record while other revisions still
        # depend on the shared table. Deleting it would lose cleanup ownership.
        if int(other_revisions or 0) > 0:
            return

    bind.execute(
        sa.text(f"DELETE FROM {OWNERSHIP_TABLE} WHERE revision = :revision"),
        {"revision": revision},
    )

    if not created_ownership_table:
        return

    remaining = bind.execute(
        sa.text(f"SELECT COUNT(*) FROM {OWNERSHIP_TABLE}")
    ).scalar_one()

    if int(remaining or 0) == 0:
        op.drop_table(OWNERSHIP_TABLE)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    ownership_table_absent = OWNERSHIP_TABLE not in existing_tables
    existing_ownership = _load_ownership(bind)
    table_absent = TABLE_NAME not in existing_tables

    if table_absent:
        op.create_table(
            TABLE_NAME,
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("city_code", sa.String(length=32), nullable=True),
            sa.Column("city_name", sa.String(length=128), nullable=True),
            sa.Column("state_code", sa.String(length=8), nullable=True),
            sa.Column("country", sa.String(length=64), nullable=True),
            sa.Column("timezone", sa.String(length=64), nullable=True),
            sa.Column("tax_rate_percentage", sa.Float(), nullable=True),
            sa.Column("min_fare_cents", sa.Integer(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=True),
        )
        columns = {
            "id", "city_code", "city_name", "state_code", "country",
            "timezone", "tax_rate_percentage", "min_fare_cents", "is_active",
        }
        indexes: set[str] = set()
    else:
        columns = {column["name"] for column in inspector.get_columns(TABLE_NAME)}
        indexes = _index_names(bind)

    added_state_code = not table_absent and "state_code" not in columns
    added_state_code_index = STATE_INDEX not in indexes
    added_city_code_unique_index = CITY_UNIQUE_INDEX not in indexes

    created_ownership_table = (
        existing_ownership.get("created_ownership_table", False) or ownership_table_absent
    )
    created_table = existing_ownership.get("created_table", False) or table_absent
    created_state_code = existing_ownership.get("created_state_code", False) or added_state_code
    created_state_code_index = existing_ownership.get("created_state_code_index", False) or added_state_code_index
    created_city_code_unique_index = (
        existing_ownership.get("created_city_code_unique_index", False) or added_city_code_unique_index
    )

    if added_state_code:
        op.add_column(
            TABLE_NAME,
            sa.Column("state_code", sa.String(length=8), nullable=True),
        )
    if added_state_code_index:
        op.create_index(
            STATE_INDEX,
            TABLE_NAME,
            ["state_code"],
        )
    if added_city_code_unique_index:
        op.create_index(
            CITY_UNIQUE_INDEX,
            TABLE_NAME,
            [sa.text("lower(city_code)")],
            unique=True,
            postgresql_where=sa.text("city_code IS NOT NULL"),
            sqlite_where=sa.text("city_code IS NOT NULL"),
        )

    _persist_ownership(
        bind,
        {
            "created_ownership_table": created_ownership_table,
            "created_table": created_table,
            "created_state_code": created_state_code,
            "created_state_code_index": created_state_code_index,
            "created_city_code_unique_index": created_city_code_unique_index,
        },
    )

    bind.execute(sa.text(f"""
        UPDATE {TABLE_NAME}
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
    inspector = sa.inspect(bind)
    ownership = _load_ownership(bind)
    table_exists = TABLE_NAME in set(inspector.get_table_names())

    if table_exists and ownership.get("created_table"):
        has_rows = bind.execute(sa.text(f"SELECT 1 FROM {TABLE_NAME} LIMIT 1")).first() is not None
        if has_rows:
            raise RuntimeError(
                f"Refusing to downgrade {revision}: {TABLE_NAME} contains operating-city records and cannot be dropped automatically."
            )

    if table_exists:
        indexes = _index_names(bind)
        if ownership.get("created_city_code_unique_index") and CITY_UNIQUE_INDEX in indexes:
            op.drop_index(CITY_UNIQUE_INDEX, table_name=TABLE_NAME)
        if ownership.get("created_state_code_index") and STATE_INDEX in indexes:
            op.drop_index(STATE_INDEX, table_name=TABLE_NAME)
        if ownership.get("created_table"):
            op.drop_table(TABLE_NAME)
        else:
            columns = {column["name"] for column in inspector.get_columns(TABLE_NAME)}
            if ownership.get("created_state_code") and "state_code" in columns:
                op.drop_column(TABLE_NAME, "state_code")

    _cleanup_ownership(bind, ownership)
