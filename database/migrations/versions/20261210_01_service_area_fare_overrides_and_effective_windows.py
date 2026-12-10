"""Add service-area tariff scope and time-window-safe fare versions.

Revision ID: 20261210_01
Revises: 20261209_02
"""
from alembic import op
import sqlalchemy as sa

revision = "20261210_01"
down_revision = "20261209_02"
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


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "fare_rules" not in set(inspector.get_table_names()):
        return

    columns = {column["name"] for column in inspector.get_columns("fare_rules")}
    if "service_area_id" not in columns:
        with op.batch_alter_table("fare_rules") as batch_op:
            batch_op.add_column(sa.Column("service_area_id", sa.String(length=36), nullable=True))
            batch_op.create_foreign_key(
                "fk_fare_rules_service_area_id_geofence_zones",
                "geofence_zones",
                ["service_area_id"],
                ["id"],
                ondelete="RESTRICT",
            )
    inspector = sa.inspect(bind)
    indexes = {index.get("name") for index in inspector.get_indexes("fare_rules")}
    for name in OLD_UNIQUE_INDEXES:
        if name in indexes:
            op.drop_index(name, table_name="fare_rules")

    inspector = sa.inspect(bind)
    indexes = {index.get("name") for index in inspector.get_indexes("fare_rules")}
    for name in NEW_INDEXES:
        if name in indexes:
            op.drop_index(name, table_name="fare_rules")

    if "ix_fare_rules_service_area_id" not in {
        index.get("name") for index in sa.inspect(bind).get_indexes("fare_rules")
    }:
        op.create_index("ix_fare_rules_service_area_id", "fare_rules", ["service_area_id"])
    op.create_index(
        NEW_INDEXES[0], "fare_rules", ["category_id", "city_code"],
        unique=False,
        postgresql_where=sa.text("is_active = TRUE AND city_code IS NOT NULL AND service_area_id IS NULL"),
        sqlite_where=sa.text("is_active = 1 AND city_code IS NOT NULL AND service_area_id IS NULL"),
    )
    op.create_index(
        NEW_INDEXES[1], "fare_rules", ["category_id", "district_code"],
        unique=False,
        postgresql_where=sa.text("is_active = TRUE AND city_code IS NULL AND district_code IS NOT NULL AND service_area_id IS NULL"),
        sqlite_where=sa.text("is_active = 1 AND city_code IS NULL AND district_code IS NOT NULL AND service_area_id IS NULL"),
    )
    op.create_index(
        NEW_INDEXES[2], "fare_rules", ["category_id", "service_area_id"],
        unique=False,
        postgresql_where=sa.text("is_active = TRUE AND service_area_id IS NOT NULL"),
        sqlite_where=sa.text("is_active = 1 AND service_area_id IS NOT NULL"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "fare_rules" not in set(inspector.get_table_names()):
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

    indexes = {index.get("name") for index in inspector.get_indexes("fare_rules")}
    for name in NEW_INDEXES:
        if name in indexes:
            op.drop_index(name, table_name="fare_rules")
    op.create_index(
        OLD_UNIQUE_INDEXES[0], "fare_rules", ["category_id", "city_code"],
        unique=True,
        postgresql_where=sa.text("is_active = TRUE"),
        sqlite_where=sa.text("is_active = 1"),
    )
    op.create_index(
        OLD_UNIQUE_INDEXES[1], "fare_rules", ["category_id", "district_code"],
        unique=True,
        postgresql_where=sa.text("is_active = TRUE AND city_code IS NULL AND district_code IS NOT NULL"),
        sqlite_where=sa.text("is_active = 1 AND city_code IS NULL AND district_code IS NOT NULL"),
    )
    indexes = {index.get("name") for index in sa.inspect(bind).get_indexes("fare_rules")}
    if "ix_fare_rules_service_area_id" in indexes:
        op.drop_index("ix_fare_rules_service_area_id", table_name="fare_rules")
    with op.batch_alter_table("fare_rules") as batch_op:
        batch_op.drop_constraint("fk_fare_rules_service_area_id_geofence_zones", type_="foreignkey")
        batch_op.drop_column("service_area_id")
