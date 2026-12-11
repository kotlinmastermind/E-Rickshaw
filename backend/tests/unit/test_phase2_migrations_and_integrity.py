import pytest
import os
import tempfile
from alembic.config import Config
from alembic import command
from sqlalchemy import create_engine, inspect, text
from backend.domain.models.models import Base
from backend.domain.models import VerifiedPlace

def verify_database_integrity(db_url: str):
    eng = create_engine(db_url)
    insp = inspect(eng)
    tbls = set(insp.get_table_names())
    violations = []
    for expected in [
        "users",
        "rides",
        "payments",
        "payment_webhook_inbox",
        "idempotency_records",
        "administrative_audit_logs",
        "verified_places",
        "support_ticket_escalation_logs",
    ]:
        if expected not in tbls:
            violations.append(f"Missing table: {expected}")
    eng.dispose()
    return {"status": "PASSED" if not violations else "FAILED", "violations": violations}

def test_metadata_tables_integrity():
    """Verify all declarative models have primary keys and defined tables."""
    assert len(Base.metadata.tables) > 50, "Expected at least 50 mapped tables in Base.metadata"
    assert VerifiedPlace.__tablename__ == "verified_places"
    assert "verified_places" in Base.metadata.tables
    for table_name, table in Base.metadata.tables.items():
        assert len(table.primary_key.columns) > 0, f"Table {table_name} missing primary key"

def test_alembic_upgrade_downgrade_cycle(monkeypatch):
    """Test full Alembic migration cycle, schema alignment, and zero drift on an isolated temporary SQLite database."""
    if not os.path.exists("database/migrations/env.py"):
        pytest.skip("database/migrations/env.py is not present in repository")

    fd, temp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    if os.path.exists(temp_path):
        os.remove(temp_path)

    test_url = f"sqlite:///{temp_path}"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("DATABASE_URL_SYNC", test_url)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", test_url)

    try:
        # Upgrade to head
        command.upgrade(cfg, "head")

        # Verify tables & indexes created
        engine = create_engine(test_url)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        for tbl in (
            "users",
            "rides",
            "payments",
            "payment_webhook_inbox",
            "idempotency_records",
            "administrative_audit_logs",
            "verified_places",
            "support_ticket_escalation_logs",
        ):
            assert tbl in tables

        vp_indexes = {ix["name"] for ix in inspector.get_indexes("verified_places")}
        assert "ix_verified_places_type_city" in vp_indexes
        assert "ix_verified_places_h3_verified" in vp_indexes

        # The launch-hardening migration remains portable on SQLite: the
        # PostgreSQL-only trigger DDL is skipped while portable index DDL runs.
        payment_indexes = {ix["name"] for ix in inspector.get_indexes("payments")}
        assert "ix_payments_customer_id" in payment_indexes
        assert "ix_payments_driver_id" in payment_indexes
        geofence_indexes = {ix["name"] for ix in inspector.get_indexes("geofence_zones")}
        assert "ix_geofence_zones_type_state_name_id" in geofence_indexes

        escalation_unique_constraints = {
            item["name"]: tuple(item["column_names"])
            for item in inspector.get_unique_constraints("support_ticket_escalation_logs")
        }
        assert escalation_unique_constraints.get(
            "support_ticket_escalation_logs_idempotency_key_key"
        ) == ("idempotency_key",)
        escalation_indexes = {
            item["name"] for item in inspector.get_indexes("support_ticket_escalation_logs")
        }
        assert "ix_support_ticket_escalation_logs_idempotency_key" not in escalation_indexes

        expected_indexes = {
            "driver_locations": {"ix_driver_locations_driver_recorded"},
            "ride_assignments": {"ix_ride_assignments_status_expires", "ix_ride_assignments_ride_status_expires"},
            "rides": {
                "ix_rides_driver_status_requested",
                "ix_rides_customer_status_requested",
                "ix_rides_vehicle_category_id",
                "ix_rides_vehicle_id",
                "ix_rides_fare_rule_id",
            },
            "notifications": {"ix_notifications_delivery_next", "ix_notifications_user_read_created"},
            "sessions": {"ix_sessions_user_revoked_expires"},
            "driver_vehicle_assignments": {
                "ix_driver_vehicle_assignments_driver_id",
                "ix_driver_vehicle_assignments_vehicle_id",
            },
            "vehicles": {"ix_vehicles_category_id"},
            "driver_ratings": {"ix_driver_ratings_driver_id", "ix_driver_ratings_customer_id"},
            "fare_rules": {"ix_fare_rules_category_id"},
            "support_tickets": {"ix_support_tickets_ride_id"},
            "driver_vehicle_inspections": {"ix_dvi_driver_date", "ix_dvi_vehicle_date"},
            "driver_vehicle_inspection_photos": {"ix_driver_vehicle_inspection_photos_photo_category"},
        }
        for tbl, idx_names in expected_indexes.items():
            present = {ix["name"] for ix in inspector.get_indexes(tbl)}
            assert idx_names.issubset(present), f"Missing indexes on {tbl}: {idx_names - present}"

        photo_cols = {c["name"]: c for c in inspector.get_columns("driver_vehicle_inspection_photos")}
        for col_name in ("storage_path", "mime_type", "file_size_bytes", "created_at"):
            assert photo_cols[col_name]["nullable"] is False, f"{col_name} should be NOT NULL"

        payment_cols = {c["name"]: c for c in inspector.get_columns("payments")}
        assert payment_cols["customer_id"]["nullable"] is True
        assert payment_cols["ride_id"]["nullable"] is True

        payment_indexes = {ix["name"] for ix in inspector.get_indexes("payments")}
        assert "ix_payments_provider_order_id_unique" not in payment_indexes
        engine.dispose()

        # Test database integrity check on fresh migrated schema
        integrity_res = verify_database_integrity(test_url)
        assert integrity_res["status"] == "PASSED"
        assert len(integrity_res["violations"]) == 0

        # Zero schema drift check
        command.check(cfg)

        # Downgrade to before verified_places (20261129_02) and verify verified_places removed
        command.downgrade(cfg, "20261129_02")
        engine = create_engine(test_url)
        inspector = inspect(engine)
        assert "verified_places" not in set(inspector.get_table_names())
        # Simulate pre-existing table drift before re-upgrading
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS support_ticket_escalation_logs"))
        engine.dispose()

        # Upgrade back to head and verify zero drift again
        command.upgrade(cfg, "head")
        engine = create_engine(test_url)
        inspector = inspect(engine)
        assert "verified_places" in set(inspector.get_table_names())
        assert "support_ticket_escalation_logs" in set(inspector.get_table_names())
        escalation_constraints = {
            item["name"]: tuple(item["column_names"])
            for item in inspector.get_unique_constraints("support_ticket_escalation_logs")
        }
        assert escalation_constraints.get(
            "support_ticket_escalation_logs_idempotency_key_key"
        ) == ("idempotency_key",)
        escalation_indexes = {
            item["name"] for item in inspector.get_indexes("support_ticket_escalation_logs")
        }
        assert "ix_support_ticket_escalation_logs_idempotency_key" not in escalation_indexes
        engine.dispose()
        command.check(cfg)

    finally:
        try:
            engine.dispose()
        except Exception:
            pass
        if os.path.exists(temp_path):
            os.remove(temp_path)

