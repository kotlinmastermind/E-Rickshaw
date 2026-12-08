"""Add Pan-India serviceability policies, driver locality fields, and cross-area corridors.

Revision ID: 20261208_01
Revises: 20261207_01
Create Date: 2026-12-08
"""
from alembic import op
import sqlalchemy as sa


revision = "20261208_01"
down_revision = "20261207_01"
branch_labels = None
depends_on = None


def _add_column_if_missing(table_name: str, column: sa.Column) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns(table_name)}
    if column.name not in cols:
        with op.batch_alter_table(table_name, schema=None) as batch_op:
            batch_op.add_column(column)


def _create_index_if_missing(table_name: str, index_name: str, columns: list[str]) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return
    existing = {idx.get("name") for idx in inspector.get_indexes(table_name)}
    if index_name not in existing:
        op.create_index(index_name, table_name, columns, unique=False)


def upgrade() -> None:
    # 1. driver_profiles: pan-India registration locality fields
    _add_column_if_missing("driver_profiles", sa.Column("state_code", sa.String(length=8), nullable=True))
    _add_column_if_missing("driver_profiles", sa.Column("state_name", sa.String(length=80), nullable=True))
    _add_column_if_missing("driver_profiles", sa.Column("city_name", sa.String(length=128), nullable=True))
    _add_column_if_missing("driver_profiles", sa.Column("locality_name", sa.String(length=120), nullable=True))
    _add_column_if_missing("driver_profiles", sa.Column("postal_code", sa.String(length=10), nullable=True))
    _add_column_if_missing("driver_profiles", sa.Column("home_latitude", sa.Float(), nullable=True))
    _add_column_if_missing("driver_profiles", sa.Column("home_longitude", sa.Float(), nullable=True))
    _create_index_if_missing("driver_profiles", "ix_driver_profiles_state_code", ["state_code"])

    # 2. geofence_zones: configurable cross-area & drop-off policies
    _add_column_if_missing("geofence_zones", sa.Column("state_code", sa.String(length=8), nullable=True))
    _add_column_if_missing(
        "geofence_zones",
        sa.Column("max_trip_distance_km", sa.Float(), nullable=False, server_default="50.0"),
    )
    _add_column_if_missing(
        "geofence_zones",
        sa.Column("allow_cross_area_trips", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    _add_column_if_missing(
        "geofence_zones",
        sa.Column("allow_inter_city_trips", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    _add_column_if_missing(
        "geofence_zones",
        sa.Column("allow_inter_state_trips", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    _add_column_if_missing(
        "geofence_zones",
        sa.Column("outside_destination_policy", sa.String(length=32), nullable=False, server_default="DENY"),
    )
    _add_column_if_missing("geofence_zones", sa.Column("max_outside_drop_distance_km", sa.Float(), nullable=True))
    _create_index_if_missing("geofence_zones", "ix_geofence_zones_state_code", ["state_code"])

    # 3. fare_rules: inter-area / inter-city / inter-state / outside-area surcharges
    _add_column_if_missing(
        "fare_rules",
        sa.Column("inter_area_surcharge_cents", sa.Integer(), nullable=False, server_default="0"),
    )
    _add_column_if_missing(
        "fare_rules",
        sa.Column("inter_city_surcharge_cents", sa.Integer(), nullable=False, server_default="0"),
    )
    _add_column_if_missing(
        "fare_rules",
        sa.Column("inter_state_surcharge_cents", sa.Integer(), nullable=False, server_default="0"),
    )
    _add_column_if_missing(
        "fare_rules",
        sa.Column("outside_area_surcharge_cents", sa.Integer(), nullable=False, server_default="0"),
    )

    # 4. rides: cross-area destination & corridor metadata
    _add_column_if_missing("rides", sa.Column("destination_service_area_id", sa.String(length=36), nullable=True))
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "rides" in set(inspector.get_table_names()):
        fks = inspector.get_foreign_keys("rides")
        has_dest_fk = any(
            fk.get("constrained_columns") == ["destination_service_area_id"]
            and fk.get("referred_table") == "geofence_zones"
            for fk in fks
        )
        if not has_dest_fk:
            with op.batch_alter_table("rides", schema=None) as batch_op:
                batch_op.create_foreign_key(
                    "fk_rides_destination_service_area_id_geofence_zones",
                    "geofence_zones",
                    ["destination_service_area_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
    _add_column_if_missing("rides", sa.Column("corridor_id", sa.String(length=36), nullable=True))
    _add_column_if_missing(
        "rides",
        sa.Column("trip_scope", sa.String(length=32), nullable=False, server_default="SAME_AREA"),
    )
    _create_index_if_missing("rides", "ix_rides_destination_service_area_id", ["destination_service_area_id"])
    _create_index_if_missing("rides", "ix_rides_corridor_id", ["corridor_id"])

    # 5. service_area_corridors table
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "service_area_corridors" not in set(inspector.get_table_names()):
        op.create_table(
            "service_area_corridors",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("corridor_type", sa.String(length=32), nullable=False, server_default="CROSS_AREA"),
            sa.Column("origin_zone_id", sa.String(length=36), sa.ForeignKey("geofence_zones.id", ondelete="CASCADE"), nullable=True),
            sa.Column("destination_zone_id", sa.String(length=36), sa.ForeignKey("geofence_zones.id", ondelete="CASCADE"), nullable=True),
            sa.Column("origin_city_code", sa.String(length=32), nullable=True),
            sa.Column("destination_city_code", sa.String(length=32), nullable=True),
            sa.Column("is_bidirectional", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("allow_inactive_destination", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("max_distance_km", sa.Float(), nullable=True),
            sa.Column("inter_area_surcharge_cents", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("fare_multiplier", sa.Float(), nullable=False, server_default="1.0"),
            sa.Column("per_km_override_cents", sa.Integer(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("created_by", sa.String(length=36), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        _create_index_if_missing("service_area_corridors", "ix_service_area_corridors_origin_zone_id", ["origin_zone_id"])
        _create_index_if_missing("service_area_corridors", "ix_service_area_corridors_destination_zone_id", ["destination_zone_id"])
        _create_index_if_missing("service_area_corridors", "ix_service_area_corridors_origin_city_code", ["origin_city_code"])
        _create_index_if_missing("service_area_corridors", "ix_service_area_corridors_destination_city_code", ["destination_city_code"])
        _create_index_if_missing("service_area_corridors", "ix_service_area_corridors_is_active", ["is_active"])


def _drop_index_if_exists(table_name: str, index_name: str) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in set(inspector.get_table_names()):
        return
    existing = {idx.get("name") for idx in inspector.get_indexes(table_name)}
    if index_name in existing:
        op.drop_index(index_name, table_name=table_name)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "service_area_corridors" in tables:
        op.drop_table("service_area_corridors")

    for index_table, index_name in (
        ("rides", "ix_rides_corridor_id"),
        ("rides", "ix_rides_destination_service_area_id"),
        ("geofence_zones", "ix_geofence_zones_state_code"),
        ("driver_profiles", "ix_driver_profiles_state_code"),
    ):
        _drop_index_if_exists(index_table, index_name)

    if "rides" in tables:
        fks = inspector.get_foreign_keys("rides")
        fk_name = next((
            fk.get("name") for fk in fks
            if fk.get("constrained_columns") == ["destination_service_area_id"]
            and fk.get("referred_table") == "geofence_zones"
            and fk.get("name")
        ), None)
        if fk_name:
            with op.batch_alter_table("rides", schema=None) as batch_op:
                batch_op.drop_constraint(fk_name, type_="foreignkey")

    for table_name, col_names in (
        ("rides", ("trip_scope", "corridor_id", "destination_service_area_id")),
        ("fare_rules", ("outside_area_surcharge_cents", "inter_state_surcharge_cents", "inter_city_surcharge_cents", "inter_area_surcharge_cents")),
        ("geofence_zones", ("max_outside_drop_distance_km", "outside_destination_policy", "allow_inter_state_trips", "allow_inter_city_trips", "allow_cross_area_trips", "max_trip_distance_km", "state_code")),
        ("driver_profiles", ("home_longitude", "home_latitude", "postal_code", "locality_name", "city_name", "state_name", "state_code")),
    ):
        if table_name not in tables:
            continue
        existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
        cols_to_drop = [col for col in col_names if col in existing_cols]
        if cols_to_drop:
            with op.batch_alter_table(table_name, schema=None) as batch_op:
                for col in cols_to_drop:
                    batch_op.drop_column(col)
