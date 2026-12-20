"""Repair service-area fare scope after the 20261210_01 revision collision.

The Pan-India QA branch and main-based rollout used the same Alembic revision
identifier for different migrations. The database can therefore report the
later head while still lacking the service_area_id column and effective-window
indexes expected by the current fare engine. This unique forward revision
reconciles the schema without touching existing fare rows.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261220_01"
down_revision = "20261215_02"
branch_labels = None
depends_on = None

OLD_UNIQUE_INDEXES = (
    "uq_fare_rules_active_category_city",
    "uq_fare_rules_active_category_district",
)
NEW_INDEXES = (
    "ix_fare_rules_active_category_city_scope",
    "ix_fare_rules_active_category_district_scope",
    "ix_fare_rules_active_category_service_area_scope",
)
SERVICE_AREA_INDEX = "ix_fare_rules_service_area_id"
SERVICE_AREA_FK = "fk_fare_rules_service_area_id_geofence_zones"


def _indexes(bind) -> set[str]:
    inspector = sa.inspect(bind)
    if "fare_rules" not in set(inspector.get_table_names()):
        return set()
    return {item.get("name") for item in inspector.get_indexes("fare_rules")}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "fare_rules" not in tables or "geofence_zones" not in tables:
        raise RuntimeError(
            "Cannot repair service-area fare scope: fare_rules or geofence_zones is missing."
        )

    columns = {item["name"] for item in inspector.get_columns("fare_rules")}
    if "service_area_id" not in columns:
        with op.batch_alter_table("fare_rules") as batch:
            batch.add_column(sa.Column("service_area_id", sa.String(length=36), nullable=True))

    foreign_keys = sa.inspect(bind).get_foreign_keys("fare_rules")
    has_service_area_fk = any(
        item.get("name") == SERVICE_AREA_FK
        or (
            item.get("constrained_columns") == ["service_area_id"]
            and item.get("referred_table") == "geofence_zones"
        )
        for item in foreign_keys
    )
    if not has_service_area_fk:
        with op.batch_alter_table("fare_rules") as batch:
            batch.create_foreign_key(
                SERVICE_AREA_FK,
                "geofence_zones",
                ["service_area_id"],
                ["id"],
                ondelete="RESTRICT",
            )

    existing_indexes = _indexes(bind)
    for name in OLD_UNIQUE_INDEXES:
        if name in existing_indexes:
            op.drop_index(name, table_name="fare_rules")
    existing_indexes = _indexes(bind)

    if SERVICE_AREA_INDEX not in existing_indexes:
        op.create_index(SERVICE_AREA_INDEX, "fare_rules", ["service_area_id"])

    index_definitions = (
        (
            NEW_INDEXES[0],
            ["category_id", "city_code"],
            "is_active = TRUE AND city_code IS NOT NULL AND service_area_id IS NULL",
            "is_active = 1 AND city_code IS NOT NULL AND service_area_id IS NULL",
        ),
        (
            NEW_INDEXES[1],
            ["category_id", "district_code"],
            "is_active = TRUE AND city_code IS NULL AND district_code IS NOT NULL AND service_area_id IS NULL",
            "is_active = 1 AND city_code IS NULL AND district_code IS NOT NULL AND service_area_id IS NULL",
        ),
        (
            NEW_INDEXES[2],
            ["category_id", "service_area_id"],
            "is_active = TRUE AND service_area_id IS NOT NULL",
            "is_active = 1 AND service_area_id IS NOT NULL",
        ),
    )
    existing_indexes = _indexes(bind)
    for name, columns, postgres_predicate, sqlite_predicate in index_definitions:
        if name not in existing_indexes:
            op.create_index(
                name,
                "fare_rules",
                columns,
                unique=False,
                postgresql_where=sa.text(postgres_predicate),
                sqlite_where=sa.text(sqlite_predicate),
            )


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "fare_rules" not in tables:
        return

    columns = {item["name"] for item in sa.inspect(bind).get_columns("fare_rules")}
    if "service_area_id" not in columns:
        return

    area_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM fare_rules WHERE service_area_id IS NOT NULL")
    ).scalar_one()
    city_duplicates = bind.execute(sa.text(
        "SELECT COUNT(*) FROM (SELECT category_id, city_code FROM fare_rules "
        "WHERE is_active = TRUE AND city_code IS NOT NULL "
        "GROUP BY category_id, city_code HAVING COUNT(*) > 1) AS duplicates"
    )).scalar_one()
    district_duplicates = bind.execute(sa.text(
        "SELECT COUNT(*) FROM (SELECT category_id, district_code FROM fare_rules "
        "WHERE is_active = TRUE AND city_code IS NULL AND district_code IS NOT NULL "
        "GROUP BY category_id, district_code HAVING COUNT(*) > 1) AS duplicates"
    )).scalar_one()
    if area_count or city_duplicates or district_duplicates:
        raise RuntimeError(
            "Cannot downgrade service-area fare scopes or effective-dated fare history safely."
        )

    existing_indexes = _indexes(bind)
    for name in NEW_INDEXES + (SERVICE_AREA_INDEX,):
        if name in existing_indexes:
            op.drop_index(name, table_name="fare_rules")

    existing_indexes = _indexes(bind)
    if OLD_UNIQUE_INDEXES[0] not in existing_indexes:
        op.create_index(
            OLD_UNIQUE_INDEXES[0],
            "fare_rules",
            ["category_id", "city_code"],
            unique=True,
            postgresql_where=sa.text("is_active = TRUE"),
            sqlite_where=sa.text("is_active = 1"),
        )
    if OLD_UNIQUE_INDEXES[1] not in existing_indexes:
        op.create_index(
            OLD_UNIQUE_INDEXES[1],
            "fare_rules",
            ["category_id", "district_code"],
            unique=True,
            postgresql_where=sa.text(
                "is_active = TRUE AND city_code IS NULL AND district_code IS NOT NULL"
            ),
            sqlite_where=sa.text(
                "is_active = 1 AND city_code IS NULL AND district_code IS NOT NULL"
            ),
        )

    foreign_keys = sa.inspect(bind).get_foreign_keys("fare_rules")
    if any(item.get("name") == SERVICE_AREA_FK for item in foreign_keys):
        with op.batch_alter_table("fare_rules") as batch:
            batch.drop_constraint(SERVICE_AREA_FK, type_="foreignkey")
            batch.drop_column("service_area_id")
    else:
        with op.batch_alter_table("fare_rules") as batch:
            batch.drop_column("service_area_id")
