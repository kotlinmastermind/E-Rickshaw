"""Regression coverage for the district-aware operating-city migration."""
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


def test_district_city_migration_supports_legacy_not_null_columns_and_is_idempotent(tmp_path):
    migration_path = (
        Path(__file__).resolve().parents[3]
        / "database/migrations/versions/20261208_02_district_aware_operating_cities_and_fares.py"
    )
    spec = importlib.util.spec_from_file_location("migration_20261208_02_not_null", migration_path)
    migration = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(migration)

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy_not_null_city_config.db'}")
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE multi_city_operating_configs (
                    id VARCHAR(36) PRIMARY KEY,
                    city_code VARCHAR(32),
                    city_name VARCHAR(128),
                    state_code VARCHAR(8),
                    country VARCHAR(64),
                    timezone VARCHAR(64),
                    tax_rate_percentage FLOAT NOT NULL,
                    min_fare_cents INTEGER NOT NULL,
                    is_active BOOLEAN NOT NULL
                )
            """))
            conn.execute(text("""
                INSERT INTO multi_city_operating_configs
                    (id, city_code, city_name, state_code, country, timezone,
                     tax_rate_percentage, min_fare_cents, is_active)
                VALUES ('existing-patna', 'PATNA', 'Patna', 'BR', 'IND',
                        'Asia/Kolkata', 2.5, 4500, TRUE)
            """))
            conn.execute(text("""
                CREATE TABLE fare_rules (
                    id VARCHAR(36) PRIMARY KEY,
                    category_id VARCHAR(36),
                    city_code VARCHAR(32),
                    is_active BOOLEAN
                )
            """))

        # Run twice to verify both strict NOT NULL compatibility and idempotence.
        for _ in range(2):
            with engine.begin() as conn:
                context = MigrationContext.configure(conn)
                with Operations.context(context):
                    migration.upgrade()

        with engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT city_code, tax_rate_percentage, min_fare_cents,
                       district_code, district_name
                  FROM multi_city_operating_configs
                 ORDER BY city_code
            """)).mappings().all()

        assert len(rows) == 4
        by_city = {row["city_code"]: row for row in rows}
        assert set(by_city) == {"HAJIPUR", "PATNA", "SAMASTIPUR", "CHAPRA"}

        # Existing city-specific legacy configuration is never overwritten.
        assert by_city["PATNA"]["tax_rate_percentage"] == 2.5
        assert by_city["PATNA"]["min_fare_cents"] == 4500

        # New directory rows satisfy legacy NOT NULL constraints with the
        # current neutral Bihar tax setting and owner-approved ₹30 minimum.
        for city_code in {"HAJIPUR", "SAMASTIPUR", "CHAPRA"}:
            assert by_city[city_code]["tax_rate_percentage"] == 0.0
            assert by_city[city_code]["min_fare_cents"] == 3000

        assert by_city["HAJIPUR"]["district_code"] == "VAISHALI"
        assert by_city["PATNA"]["district_code"] == "PATNA"
        assert by_city["SAMASTIPUR"]["district_code"] == "SAMASTIPUR"
        assert by_city["CHAPRA"]["district_code"] == "SARAN"
        assert "ix_multi_city_operating_configs_district_code" in {
            item["name"] for item in inspect(engine).get_indexes("multi_city_operating_configs")
        }
    finally:
        engine.dispose()
