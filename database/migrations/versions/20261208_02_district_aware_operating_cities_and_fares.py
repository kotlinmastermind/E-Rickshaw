""""Add district-scoped tariff fallback and the initial Bihar district directory.

Revision ID: 20261208_02
Revises: 20261208_01
Create Date: 2026-12-08
"""
import uuid

from alembic import op
import sqlalchemy as sa

revision = "20261208_02"
down_revision = "20261208_01"
branch_labels = None
depends_on = None


def _add_column_if_missing(table: str, column: sa.Column) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table not in set(inspector.get_table_names()):
        return
    existing = {item["name"] for item in inspector.get_columns(table)}
    if column.name not in existing:
        with op.batch_alter_table(table) as batch:
            batch.add_column(column)


def _create_index_if_missing(name: str, table: str, columns, *, unique=False, postgresql_where=None, sqlite_where=None):
    bind = op.get_bind()
    if table not in set(sa.inspect(bind).get_table_names()):
        return
    existing = {item.get("name") for item in sa.inspect(bind).get_indexes(table)}
    if name not in existing:
        op.create_index(
            name, table, columns, unique=unique,
            postgresql_where=postgresql_where, sqlite_where=sqlite_where,
        )


def upgrade() -> None:
    _add_column_if_missing("multi_city_operating_configs", sa.Column("district_code", sa.String(length=32), nullable=True))
    _add_column_if_missing("multi_city_operating_configs", sa.Column("district_name", sa.String(length=128), nullable=True))
    _add_column_if_missing("fare_rules", sa.Column("district_code", sa.String(length=32), nullable=True))

    _create_index_if_missing("ix_multi_city_operating_configs_district_code", "multi_city_operating_configs", ["district_code"])
    _create_index_if_missing("ix_fare_rules_district_code", "fare_rules", ["district_code"])
    _create_index_if_missing(
        "uq_fare_rules_active_category_district", "fare_rules",
        ["category_id", "district_code"], unique=True,
        postgresql_where=sa.text("is_active = TRUE AND city_code IS NULL AND district_code IS NOT NULL"),
        sqlite_where=sa.text("is_active = 1 AND city_code IS NULL AND district_code IS NOT NULL"),
    )

    # Seed only geographic directory metadata. No geofences, tariffs, or driver
    # assignments are created/activated by this migration.
    bind = op.get_bind()
    if "multi_city_operating_configs" not in set(sa.inspect(bind).get_table_names()):
        return

    districts = [
        ("HAJIPUR", "Hajipur", "VAISHALI", "Vaishali"),
        ("PATNA", "Patna", "PATNA", "Patna"),
        ("SAMASTIPUR", "Samastipur", "SAMASTIPUR", "Samastipur"),
        ("CHAPRA", "Chapra", "SARAN", "Saran"),
    ]
    for city_code, city_name, district_code, district_name in districts:
        existing = bind.execute(
            sa.text("SELECT id FROM multi_city_operating_configs WHERE upper(city_code) = :code LIMIT 1"),
            {"code": city_code},
        ).scalar_one_or_none()
        values = {
            "city_name": city_name,
            "district_code": district_code,
            "district_name": district_name,
            "state_code": "BR",
            "country": "IND",
            "timezone": "Asia/Kolkata",
        }
        if existing:
            bind.execute(
                sa.text("""
                    UPDATE multi_city_operating_configs
                    SET city_name = :city_name,
                        district_code = :district_code,
                        district_name = :district_name,
                        state_code = :state_code,
                        country = :country,
                        timezone = :timezone
                    WHERE id = :id
                """),
                {**values, "id": existing},
            )
        else:
            # Legacy production schemas may enforce NOT NULL on these columns,
            # even though newer model definitions allow NULL. Use the Bihar
            # fare configuration's neutral tax rate and owner-approved ₹30
            # minimum; the later fare-seed revision remains authoritative for
            # the tariff rules themselves.
            bind.execute(
                sa.text("""
                    INSERT INTO multi_city_operating_configs
                        (id, city_code, city_name, district_code, district_name,
                         state_code, country, timezone, tax_rate_percentage,
                         min_fare_cents, is_active)
                    VALUES
                        (:id, :city_code, :city_name, :district_code, :district_name,
                         :state_code, :country, :timezone, 0.0, 3000, TRUE)
                """),
                {
                    **values,
                    "id": str(uuid.uuid4()),
                    "city_code": city_code,
                },
            )


def downgrade() -> None:
    # Keep the four directory rows: admins may have attached operational data
    # after deployment. Removing the metadata columns is the only safe rollback.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "fare_rules" in set(inspector.get_table_names()):
        indexes = {item.get("name") for item in inspector.get_indexes("fare_rules")}
        if "uq_fare_rules_active_category_district" in indexes:
            op.drop_index("uq_fare_rules_active_category_district", table_name="fare_rules")
        if "ix_fare_rules_district_code" in indexes:
            op.drop_index("ix_fare_rules_district_code", table_name="fare_rules")
        columns = {item["name"] for item in inspector.get_columns("fare_rules")}
        if "district_code" in columns:
            op.drop_column("fare_rules", "district_code")
    if "multi_city_operating_configs" in set(inspector.get_table_names()):
        indexes = {item.get("name") for item in inspector.get_indexes("multi_city_operating_configs")}
        if "ix_multi_city_operating_configs_district_code" in indexes:
            op.drop_index("ix_multi_city_operating_configs_district_code", table_name="multi_city_operating_configs")
        columns = {item["name"] for item in inspector.get_columns("multi_city_operating_configs")}
        if "district_name" in columns:
            op.drop_column("multi_city_operating_configs", "district_name")
        if "district_code" in columns:
            op.drop_column("multi_city_operating_configs", "district_code")
