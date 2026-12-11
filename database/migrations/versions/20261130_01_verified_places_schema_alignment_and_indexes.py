"""Add verified_places table, reconcile schema drift, and add hot-path/FK indexes.

Revision ID: 20261130_01
Revises: 20261129_02
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa


revision = "20261130_01"
down_revision = "20261129_02"
branch_labels = None
depends_on = None


_VERIFIED_PLACES_INDEXES = (
    ("ix_verified_places_name", ["name"], False),
    ("ix_verified_places_normalized_name", ["normalized_name"], False),
    ("ix_verified_places_place_type", ["place_type"], False),
    ("ix_verified_places_category", ["category"], False),
    ("ix_verified_places_city", ["city"], False),
    ("ix_verified_places_pincode", ["pincode"], False),
    ("ix_verified_places_h3_index", ["h3_index"], False),
    ("ix_verified_places_is_verified", ["is_verified"], False),
    ("ix_verified_places_type_city", ["place_type", "city"], False),
    ("ix_verified_places_h3_verified", ["h3_index", "is_verified"], False),
)

_PERF_INDEXES = (
    ("driver_locations", "ix_driver_locations_driver_recorded", ["driver_id", "recorded_at"], False),
    ("ride_assignments", "ix_ride_assignments_status_expires", ["status", "expires_at"], False),
    ("ride_assignments", "ix_ride_assignments_ride_status_expires", ["ride_id", "status", "expires_at"], False),
    ("rides", "ix_rides_driver_status_requested", ["assigned_driver_id", "status", "requested_at"], False),
    ("rides", "ix_rides_customer_status_requested", ["customer_id", "status", "requested_at"], False),
    ("rides", "ix_rides_vehicle_category_id", ["vehicle_category_id"], False),
    ("rides", "ix_rides_vehicle_id", ["vehicle_id"], False),
    ("rides", "ix_rides_fare_rule_id", ["fare_rule_id"], False),
    ("notifications", "ix_notifications_delivery_next", ["delivery_status", "next_attempt_at"], False),
    ("notifications", "ix_notifications_user_read_created", ["user_id", "is_read", "created_at"], False),
    ("sessions", "ix_sessions_user_revoked_expires", ["user_id", "is_revoked", "expires_at"], False),
    ("driver_vehicle_assignments", "ix_driver_vehicle_assignments_driver_id", ["driver_id"], False),
    ("driver_vehicle_assignments", "ix_driver_vehicle_assignments_vehicle_id", ["vehicle_id"], False),
    ("vehicles", "ix_vehicles_category_id", ["category_id"], False),
    ("driver_ratings", "ix_driver_ratings_driver_id", ["driver_id"], False),
    ("driver_ratings", "ix_driver_ratings_customer_id", ["customer_id"], False),
    ("fare_rules", "ix_fare_rules_category_id", ["category_id"], False),
    ("support_tickets", "ix_support_tickets_ride_id", ["ride_id"], False),
)


def _ensure_index(inspector, existing_tables: set[str], table_name: str, index_name: str, columns: list[str], unique: bool = False) -> None:
    if table_name not in existing_tables:
        return
    existing_indexes = {ix["name"] for ix in inspector.get_indexes(table_name)}
    if index_name not in existing_indexes:
        op.create_index(index_name, table_name, columns, unique=unique)


def _drop_index_if_exists(inspector, existing_tables: set[str], table_name: str, index_name: str) -> None:
    if table_name not in existing_tables:
        return
    existing_indexes = {ix["name"] for ix in inspector.get_indexes(table_name)}
    if index_name in existing_indexes:
        op.drop_index(index_name, table_name=table_name)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    # 1. Reconcile payments duplicate/drifted unique index
    _drop_index_if_exists(inspector, existing_tables, "payments", "ix_payments_provider_order_id_unique")
    _ensure_index(inspector, existing_tables, "payments", "ix_payments_provider_order_id", ["provider_order_id"], unique=True)

    # 2. Create verified_places table if missing, and ensure all indexes
    if "verified_places" not in existing_tables:
        op.create_table(
            "verified_places",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("name", sa.String(length=180), nullable=False),
            sa.Column("normalized_name", sa.String(length=180), nullable=False),
            sa.Column("aliases_json", sa.Text(), nullable=True),
            sa.Column("full_address", sa.String(length=500), nullable=False),
            sa.Column("place_type", sa.String(length=32), nullable=False),
            sa.Column("category", sa.String(length=64), nullable=True),
            sa.Column("city", sa.String(length=100), nullable=True),
            sa.Column("district", sa.String(length=100), nullable=True),
            sa.Column("state", sa.String(length=100), nullable=True),
            sa.Column("pincode", sa.String(length=10), nullable=True),
            sa.Column("latitude", sa.Float(), nullable=False),
            sa.Column("longitude", sa.Float(), nullable=False),
            sa.Column("h3_index", sa.String(length=20), nullable=True),
            sa.Column("mapbox_id", sa.String(length=128), nullable=True),
            sa.Column("osm_id", sa.String(length=64), nullable=True),
            sa.Column("popularity_score", sa.Float(), nullable=False, server_default="1.0"),
            sa.Column("verified_trip_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_verified", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("source", sa.String(length=40), nullable=False, server_default="CURATED"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("mapbox_id"),
        )
        existing_tables.add("verified_places")
        inspector = sa.inspect(bind)

    for idx_name, cols, is_unique in _VERIFIED_PLACES_INDEXES:
        _ensure_index(inspector, existing_tables, "verified_places", idx_name, cols, unique=is_unique)

    # 3. Ensure support_ticket_escalation_logs exists on pre-existing DBs
    if "support_ticket_escalation_logs" not in existing_tables:
        op.create_table(
            "support_ticket_escalation_logs",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("ticket_id", sa.String(length=36), nullable=False),
            sa.Column("policy_id", sa.String(length=36), nullable=True),
            sa.Column("from_priority", sa.String(length=20), nullable=False),
            sa.Column("to_priority", sa.String(length=20), nullable=False),
            sa.Column("from_squad", sa.String(length=50), nullable=False),
            sa.Column("to_squad", sa.String(length=50), nullable=False),
            sa.Column("escalation_reason", sa.Text(), nullable=False),
            sa.Column("idempotency_key", sa.String(length=128), nullable=False),
            sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["ticket_id"], ["support_tickets.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["policy_id"], ["support_escalation_policies.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "idempotency_key",
                name="support_ticket_escalation_logs_idempotency_key_key",
            ),
        )
        existing_tables.add("support_ticket_escalation_logs")
        inspector = sa.inspect(bind)

    _ensure_index(inspector, existing_tables, "support_ticket_escalation_logs", "ix_support_ticket_escalation_logs_ticket_id", ["ticket_id"])
    _ensure_index(inspector, existing_tables, "support_ticket_escalation_logs", "ix_support_ticket_escalation_logs_idempotency_key", ["idempotency_key"], unique=True)

    # 4. Ensure corporate_accounts.billing_contact_email exists
    if "corporate_accounts" in existing_tables:
        corp_cols = {c["name"] for c in inspector.get_columns("corporate_accounts")}
        if "billing_contact_email" not in corp_cols:
            op.add_column("corporate_accounts", sa.Column("billing_contact_email", sa.String(length=128), nullable=True))

    # 5. Ensure corporate_invoices indexes / constraints
    if "corporate_invoices" in existing_tables:
        _ensure_index(inspector, existing_tables, "corporate_invoices", "ix_corporate_invoices_corporate_id", ["corporate_id"])
        _ensure_index(inspector, existing_tables, "corporate_invoices", "ix_corporate_invoices_invoice_number", ["invoice_number"], unique=True)
        if bind.dialect.name == "postgresql":
            for fk in inspector.get_foreign_keys("corporate_invoices"):
                if fk.get("constrained_columns") == ["corporate_id"] and fk.get("referred_table") == "corporate_accounts":
                    if (fk.get("options") or {}).get("ondelete") != "CASCADE" and fk.get("name"):
                        op.drop_constraint(fk["name"], "corporate_invoices", type_="foreignkey")
                        op.create_foreign_key(
                            "fk_corporate_invoices_corporate_id",
                            "corporate_invoices",
                            "corporate_accounts",
                            ["corporate_id"],
                            ["id"],
                            ondelete="CASCADE",
                        )

    # 6. Ensure ride_commission_snapshots.ride_id FK uses ON DELETE RESTRICT on PostgreSQL
    if "ride_commission_snapshots" in existing_tables and bind.dialect.name == "postgresql":
        for fk in inspector.get_foreign_keys("ride_commission_snapshots"):
            if fk.get("constrained_columns") == ["ride_id"] and fk.get("referred_table") == "rides":
                if (fk.get("options") or {}).get("ondelete") != "RESTRICT" and fk.get("name"):
                    op.drop_constraint(fk["name"], "ride_commission_snapshots", type_="foreignkey")
                    op.create_foreign_key(
                        "fk_ride_commission_snapshots_ride_id_rides",
                        "ride_commission_snapshots",
                        "rides",
                        ["ride_id"],
                        ["id"],
                        ondelete="RESTRICT",
                    )

    # 7. Align driver_vehicle_inspections and driver_vehicle_inspection_photos
    if "driver_vehicle_inspections" in existing_tables:
        _drop_index_if_exists(inspector, existing_tables, "driver_vehicle_inspections", "ix_driver_vehicle_inspections_status")
        _ensure_index(inspector, existing_tables, "driver_vehicle_inspections", "ix_driver_vehicle_inspections_inspection_status", ["inspection_status"])
        _ensure_index(inspector, existing_tables, "driver_vehicle_inspections", "ix_dvi_driver_date", ["driver_id", "inspection_date"])
        _ensure_index(inspector, existing_tables, "driver_vehicle_inspections", "ix_dvi_vehicle_date", ["vehicle_id", "inspection_date"])

    if "driver_vehicle_inspection_photos" in existing_tables:
        photo_cols = {c["name"]: c for c in inspector.get_columns("driver_vehicle_inspection_photos")}
        needs_not_null = any(
            photo_cols.get(col_name, {}).get("nullable", True)
            for col_name in ("storage_path", "mime_type", "file_size_bytes", "created_at")
        )
        if needs_not_null:
            if photo_cols.get("storage_path", {}).get("nullable", True):
                op.execute(sa.text("UPDATE driver_vehicle_inspection_photos SET storage_path = '' WHERE storage_path IS NULL"))
            if photo_cols.get("mime_type", {}).get("nullable", True):
                op.execute(sa.text("UPDATE driver_vehicle_inspection_photos SET mime_type = 'image/jpeg' WHERE mime_type IS NULL"))
            if photo_cols.get("file_size_bytes", {}).get("nullable", True):
                op.execute(sa.text("UPDATE driver_vehicle_inspection_photos SET file_size_bytes = 0 WHERE file_size_bytes IS NULL"))
            if photo_cols.get("created_at", {}).get("nullable", True):
                op.execute(sa.text("UPDATE driver_vehicle_inspection_photos SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"))

            with op.batch_alter_table("driver_vehicle_inspection_photos", schema=None) as batch_op:
                if photo_cols.get("storage_path", {}).get("nullable", True):
                    batch_op.alter_column("storage_path", existing_type=sa.String(length=512), nullable=False)
                if photo_cols.get("mime_type", {}).get("nullable", True):
                    batch_op.alter_column("mime_type", existing_type=sa.String(length=100), nullable=False)
                if photo_cols.get("file_size_bytes", {}).get("nullable", True):
                    batch_op.alter_column("file_size_bytes", existing_type=sa.Integer(), nullable=False)
                if photo_cols.get("created_at", {}).get("nullable", True):
                    batch_op.alter_column("created_at", existing_type=sa.DateTime(timezone=True), nullable=False)

        _drop_index_if_exists(inspector, existing_tables, "driver_vehicle_inspection_photos", "ix_driver_vehicle_inspection_photos_category")
        _ensure_index(inspector, existing_tables, "driver_vehicle_inspection_photos", "ix_driver_vehicle_inspection_photos_photo_category", ["photo_category"])

    # 8. Hot-path & critical FK indexes (PERF-012)
    for table_name, index_name, columns, is_unique in _PERF_INDEXES:
        _ensure_index(inspector, existing_tables, table_name, index_name, columns, unique=is_unique)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    for table_name, index_name, _columns, _is_unique in reversed(_PERF_INDEXES):
        _drop_index_if_exists(inspector, existing_tables, table_name, index_name)

    _drop_index_if_exists(inspector, existing_tables, "driver_vehicle_inspection_photos", "ix_driver_vehicle_inspection_photos_photo_category")
    _drop_index_if_exists(inspector, existing_tables, "driver_vehicle_inspections", "ix_dvi_vehicle_date")
    _drop_index_if_exists(inspector, existing_tables, "driver_vehicle_inspections", "ix_dvi_driver_date")

    if "verified_places" in existing_tables:
        for idx_name, _cols, _is_unique in reversed(_VERIFIED_PLACES_INDEXES):
            _drop_index_if_exists(inspector, existing_tables, "verified_places", idx_name)
        op.drop_table("verified_places")

    _ensure_index(inspector, existing_tables, "payments", "ix_payments_provider_order_id_unique", ["provider_order_id"], unique=True)
