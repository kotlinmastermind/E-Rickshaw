"""Reconcile Bihar standard fares after the historic 20261209_01 revision collision.

Revision 20261209_01 was previously deployed to QA as the district-directory
migration before that migration was renumbered to 20261208_02. Alembic therefore
considered the later tariff seed carrying the reused 20261209_01 identifier
already applied. This uniquely identified revision repairs both city overrides
and district defaults without replacing any active Admin-managed tariff.
"""
from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = "20261210_01"
down_revision = "20261209_01"
branch_labels = None
depends_on = None

CITY_ROWS = (
    ("HAJIPUR", "Hajipur", "VAISHALI", "Vaishali"),
    ("PATNA", "Patna", "PATNA", "Patna"),
    ("SAMASTIPUR", "Samastipur", "SAMASTIPUR", "Samastipur"),
    ("CHAPRA", "Chapra", "SARAN", "Saran"),
)
CATEGORY_CODE = "E_RICKSHAW_STANDARD"
OWNER_APPROVED_REASON = "Owner-approved Bihar standard e-rickshaw launch tariff"


def _ensure_city_directory(bind, city_code: str, city_name: str, district_code: str, district_name: str) -> None:
    existing = bind.execute(
        sa.text(
            "SELECT id FROM multi_city_operating_configs "
            "WHERE upper(city_code) = :city_code LIMIT 1"
        ),
        {"city_code": city_code},
    ).scalar_one_or_none()

    if existing:
        # These four city-to-district mappings are explicit launch configuration.
        # Keep an Admin-edited minimum-fare value; only fill its missing value.
        bind.execute(
            sa.text(
                """
                UPDATE multi_city_operating_configs
                   SET city_name = :city_name,
                       district_code = :district_code,
                       district_name = :district_name,
                       state_code = 'BR',
                       country = 'IND',
                       timezone = 'Asia/Kolkata',
                       min_fare_cents = COALESCE(min_fare_cents, 3000)
                 WHERE id = :city_id
                """
            ),
            {
                "city_id": existing,
                "city_name": city_name,
                "district_code": district_code,
                "district_name": district_name,
            },
        )
        return

    bind.execute(
        sa.text(
            """
            INSERT INTO multi_city_operating_configs (
                id, city_code, city_name, district_code, district_name,
                state_code, country, timezone, min_fare_cents, is_active
            ) VALUES (
                :id, :city_code, :city_name, :district_code, :district_name,
                'BR', 'IND', 'Asia/Kolkata', 3000, TRUE
            )
            """
        ),
        {
            "id": str(uuid4()),
            "city_code": city_code,
            "city_name": city_name,
            "district_code": district_code,
            "district_name": district_name,
        },
    )


def _has_active_rule(bind, category_id: str, *, city_code=None, district_code=None) -> bool:
    if city_code is not None:
        query = sa.text(
            """
            SELECT id FROM fare_rules
             WHERE category_id = :category_id
               AND upper(city_code) = :scope_code
               AND is_active IS TRUE
             LIMIT 1
            """
        )
        scope_code = city_code
    else:
        query = sa.text(
            """
            SELECT id FROM fare_rules
             WHERE category_id = :category_id
               AND city_code IS NULL
               AND upper(district_code) = :scope_code
               AND is_active IS TRUE
             LIMIT 1
            """
        )
        scope_code = district_code

    return bind.execute(
        query,
        {"category_id": category_id, "scope_code": scope_code},
    ).scalar_one_or_none() is not None


def _next_version(bind, category_id: str, *, city_code=None, district_code=None) -> int:
    if city_code is not None:
        query = sa.text(
            """
            SELECT COALESCE(MAX(version), 0) + 1
              FROM fare_rules
             WHERE category_id = :category_id
               AND upper(city_code) = :scope_code
            """
        )
        scope_code = city_code
    else:
        query = sa.text(
            """
            SELECT COALESCE(MAX(version), 0) + 1
              FROM fare_rules
             WHERE category_id = :category_id
               AND city_code IS NULL
               AND upper(district_code) = :scope_code
            """
        )
        scope_code = district_code

    return int(bind.execute(
        query,
        {"category_id": category_id, "scope_code": scope_code},
    ).scalar_one())


def _insert_approved_rule(bind, category_id: str, *, city_code=None, district_code: str) -> None:
    if _has_active_rule(
        bind,
        category_id,
        city_code=city_code,
        district_code=None if city_code is not None else district_code,
    ):
        return

    version = _next_version(
        bind,
        category_id,
        city_code=city_code,
        district_code=None if city_code is not None else district_code,
    )
    bind.execute(
        sa.text(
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
                :id, :category_id, :city_code, :district_code, :version,
                1000, 2000, 100,
                3000, 0,
                1.0, 0,
                0, 0,
                NULL, 0, 0,
                0, 0,
                0, 0,
                TRUE, CURRENT_TIMESTAMP, NULL,
                NULL, CURRENT_TIMESTAMP, 'ACTIVE',
                NULL, NULL, :approval_reason
            )
            """
        ),
        {
            "id": str(uuid4()),
            "category_id": category_id,
            "city_code": city_code,
            "district_code": district_code,
            "version": version,
            "approval_reason": OWNER_APPROVED_REASON,
        },
    )


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    required_tables = {"multi_city_operating_configs", "vehicle_categories", "fare_rules"}
    missing_tables = required_tables - tables
    if missing_tables:
        raise RuntimeError(
            "Cannot seed Bihar fares; required tables are missing: "
            + ", ".join(sorted(missing_tables))
        )

    category_id = bind.execute(
        sa.text("SELECT id FROM vehicle_categories WHERE code = :code LIMIT 1"),
        {"code": CATEGORY_CODE},
    ).scalar_one_or_none()
    if not category_id:
        raise RuntimeError(
            f"Required vehicle category '{CATEGORY_CODE}' is missing; "
            "apply the standard vehicle-category seed before Bihar fare seeds."
        )

    for city_code, city_name, district_code, district_name in CITY_ROWS:
        _ensure_city_directory(
            bind,
            city_code,
            city_name,
            district_code,
            district_name,
        )

        # Exact city rules are the more-specific launch prices.
        _insert_approved_rule(
            bind,
            category_id,
            city_code=city_code,
            district_code=district_code,
        )

        # District defaults cover other registered towns/localities in the
        # district; a city-specific active rule always wins during resolution.
        _insert_approved_rule(
            bind,
            category_id,
            district_code=district_code,
        )


def downgrade() -> None:
    # This is operational tariff data. Never remove Admin-visible prices or
    # historical fare snapshots as an automatic schema rollback side effect.
    pass
