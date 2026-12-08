import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "database"
    / "migrations"
    / "versions"
    / "20261210_01_reconcile_bihar_standard_fare_seeds.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "bihar_fare_seed_revision_recovery",
        MIGRATION_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_schema(connection):
    connection.exec_driver_sql(
        """
        CREATE TABLE vehicle_categories (
            id TEXT PRIMARY KEY,
            code TEXT NOT NULL UNIQUE
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE multi_city_operating_configs (
            id TEXT PRIMARY KEY,
            city_code TEXT NOT NULL UNIQUE,
            city_name TEXT,
            district_code TEXT,
            district_name TEXT,
            state_code TEXT,
            country TEXT,
            timezone TEXT,
            min_fare_cents INTEGER,
            is_active BOOLEAN
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE fare_rules (
            id TEXT PRIMARY KEY,
            category_id TEXT NOT NULL,
            city_code TEXT,
            district_code TEXT,
            version INTEGER NOT NULL,
            base_fare_cents INTEGER NOT NULL,
            per_km_cents INTEGER NOT NULL,
            per_minute_cents INTEGER NOT NULL,
            minimum_fare_cents INTEGER NOT NULL,
            cancellation_fee_cents INTEGER NOT NULL,
            surge_multiplier FLOAT NOT NULL,
            grace_waiting_minutes INTEGER NOT NULL,
            per_minute_waiting_cents INTEGER NOT NULL,
            shared_discount_percentage FLOAT NOT NULL,
            fare_cap_cents INTEGER,
            tax_percentage FLOAT NOT NULL,
            amenities_fee_cents INTEGER NOT NULL,
            inter_area_surcharge_cents INTEGER NOT NULL,
            inter_city_surcharge_cents INTEGER NOT NULL,
            inter_state_surcharge_cents INTEGER NOT NULL,
            outside_area_surcharge_cents INTEGER NOT NULL,
            is_active BOOLEAN NOT NULL,
            effective_from DATETIME NOT NULL,
            effective_until DATETIME,
            created_by TEXT,
            created_at DATETIME NOT NULL,
            workflow_status TEXT NOT NULL,
            approved_by TEXT,
            approved_at DATETIME,
            approval_reason TEXT
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_fare_rules_active_category_city
            ON fare_rules(category_id, city_code)
            WHERE is_active = 1
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_fare_rules_active_category_district
            ON fare_rules(category_id, district_code)
            WHERE is_active = 1
              AND city_code IS NULL
              AND district_code IS NOT NULL
        """
    )


def _insert_existing_rule(
    connection,
    *,
    rule_id,
    city_code=None,
    district_code=None,
    base_fare_cents=2222,
):
    connection.execute(
        text(
            """
            INSERT INTO fare_rules (
                id, category_id, city_code, district_code, version,
                base_fare_cents, per_km_cents, per_minute_cents,
                minimum_fare_cents, cancellation_fee_cents,
                surge_multiplier, grace_waiting_minutes,
                per_minute_waiting_cents, shared_discount_percentage,
                fare_cap_cents, tax_percentage, amenities_fee_cents,
                inter_area_surcharge_cents, inter_city_surcharge_cents,
                inter_state_surcharge_cents, outside_area_surcharge_cents,
                is_active, effective_from, effective_until,
                created_by, created_at, workflow_status,
                approved_by, approved_at, approval_reason
            ) VALUES (
                :id, 'category-1', :city_code, :district_code, 7,
                :base_fare_cents, 777, 7,
                3333, 99,
                1.25, 5,
                10, 12.5,
                NULL, 5, 25,
                1, 2, 3, 4,
                TRUE, CURRENT_TIMESTAMP, NULL,
                NULL, CURRENT_TIMESTAMP, 'ACTIVE',
                NULL, NULL, 'existing Admin tariff'
            )
            """
        ),
        {
            "id": rule_id,
            "city_code": city_code,
            "district_code": district_code,
            "base_fare_cents": base_fare_cents,
        },
    )


def test_recovery_migration_seeds_city_and_district_scopes_idempotently():
    migration = _load_migration()
    engine = create_engine("sqlite://")

    with engine.begin() as connection:
        _create_schema(connection)
        connection.execute(
            text(
                "INSERT INTO vehicle_categories(id, code) "
                "VALUES ('category-1', 'E_RICKSHAW_STANDARD')"
            )
        )
        for city_code, city_name, district_code, district_name in migration.CITY_ROWS:
            connection.execute(
                text(
                    """
                    INSERT INTO multi_city_operating_configs (
                        id, city_code, city_name, district_code, district_name,
                        state_code, country, timezone, min_fare_cents, is_active
                    ) VALUES (
                        :id, :city_code, :city_name, :district_code, :district_name,
                        'BR', 'IND', 'Asia/Kolkata', :min_fare_cents, TRUE
                    )
                    """
                ),
                {
                    "id": f"city-{city_code.lower()}",
                    "city_code": city_code,
                    "city_name": city_name,
                    "district_code": district_code,
                    "district_name": district_name,
                    "min_fare_cents": 1500 if city_code == "PATNA" else None,
                },
            )

        # These pre-existing Admin tariffs must not be overwritten.
        _insert_existing_rule(
            connection,
            rule_id="existing-samastipur-city",
            city_code="SAMASTIPUR",
        )
        _insert_existing_rule(
            connection,
            rule_id="existing-saran-district",
            district_code="SARAN",
            base_fare_cents=3456,
        )

        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

        city_rules = connection.execute(
            text(
                """
                SELECT city_code, base_fare_cents, per_km_cents,
                       per_minute_cents, minimum_fare_cents
                  FROM fare_rules
                 WHERE category_id = 'category-1'
                   AND city_code IS NOT NULL
                """
            )
        ).mappings().all()
        district_rules = connection.execute(
            text(
                """
                SELECT district_code, base_fare_cents, per_km_cents,
                       per_minute_cents, minimum_fare_cents
                  FROM fare_rules
                 WHERE category_id = 'category-1'
                   AND city_code IS NULL
                   AND district_code IS NOT NULL
                """
            )
        ).mappings().all()

        assert {row["city_code"] for row in city_rules} == {
            "HAJIPUR", "PATNA", "SAMASTIPUR", "CHAPRA"
        }
        assert {row["district_code"] for row in district_rules} == {
            "VAISHALI", "PATNA", "SAMASTIPUR", "SARAN"
        }

        for row in city_rules:
            if row["city_code"] != "SAMASTIPUR":
                assert (
                    row["base_fare_cents"],
                    row["per_km_cents"],
                    row["per_minute_cents"],
                    row["minimum_fare_cents"],
                ) == (1000, 2000, 100, 3000)

        for row in district_rules:
            if row["district_code"] != "SARAN":
                assert (
                    row["base_fare_cents"],
                    row["per_km_cents"],
                    row["per_minute_cents"],
                    row["minimum_fare_cents"],
                ) == (1000, 2000, 100, 3000)

        assert connection.execute(
            text(
                "SELECT base_fare_cents FROM fare_rules "
                "WHERE id = 'existing-samastipur-city'"
            )
        ).scalar_one() == 2222
        assert connection.execute(
            text(
                "SELECT base_fare_cents FROM fare_rules "
                "WHERE id = 'existing-saran-district'"
            )
        ).scalar_one() == 3456

        directory_fares = dict(
            connection.execute(
                text(
                    "SELECT city_code, min_fare_cents "
                    "FROM multi_city_operating_configs"
                )
            ).all()
        )
        assert directory_fares["PATNA"] == 1500
        assert all(
            directory_fares[city_code] == 3000
            for city_code in ("HAJIPUR", "SAMASTIPUR", "CHAPRA")
        )

        # A repeated invocation must preserve existing IDs and row counts.
        first_count = connection.execute(
            text("SELECT count(*) FROM fare_rules")
        ).scalar_one()
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        second_count = connection.execute(
            text("SELECT count(*) FROM fare_rules")
        ).scalar_one()
        assert first_count == second_count == 8

    engine.dispose()


def test_recovery_migration_fails_loudly_without_required_vehicle_category():
    migration = _load_migration()
    engine = create_engine("sqlite://")

    with engine.begin() as connection:
        _create_schema(connection)
        with Operations.context(MigrationContext.configure(connection)):
            with pytest.raises(RuntimeError, match="E_RICKSHAW_STANDARD"):
                migration.upgrade()

    engine.dispose()
