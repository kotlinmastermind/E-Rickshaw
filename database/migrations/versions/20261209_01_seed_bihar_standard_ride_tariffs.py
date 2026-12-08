"""Seed the owner-approved standard e-rickshaw launch tariffs for four Bihar cities.

The migration is additive: existing city configuration and active city/category
fare rules are preserved. New tariffs contain only the rates explicitly supplied
by the business owner; unspecified monetary add-ons are zero.
"""
from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = "20261209_01"
down_revision = "20261208_01"
branch_labels = None
depends_on = None

CITY_ROWS = (
    ("HAJIPUR", "Hajipur", "BR"),
    ("PATNA", "Patna", "BR"),
    ("SAMASTIPUR", "Samastipur", "BR"),
    ("CHAPRA", "Chapra", "BR"),
)
CATEGORY_CODE = "E_RICKSHAW_STANDARD"


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "multi_city_operating_configs" not in tables or "fare_rules" not in tables:
        return

    # Register city directory entries and publish the approved minimum fare.
    for city_code, city_name, state_code in CITY_ROWS:
        existing = bind.execute(
            sa.text(
                "SELECT id FROM multi_city_operating_configs "
                "WHERE lower(city_code) = lower(:city_code) LIMIT 1"
            ),
            {"city_code": city_code},
        ).scalar_one_or_none()
        if existing:
            bind.execute(
                sa.text(
                    "UPDATE multi_city_operating_configs "
                    "SET min_fare_cents = 3000 "
                    "WHERE id = :city_id"
                ),
                {"city_id": existing},
            )
        else:
            bind.execute(
                sa.text(
                    """
                    INSERT INTO multi_city_operating_configs
                        (id, city_code, city_name, state_code, country, timezone,
                         min_fare_cents, is_active)
                    VALUES
                        (:id, :city_code, :city_name, :state_code, 'India',
                         'Asia/Kolkata', 3000, TRUE)
                    """
                ),
                {
                    "id": str(uuid4()),
                    "city_code": city_code,
                    "city_name": city_name,
                    "state_code": state_code,
                },
            )

    category_id = bind.execute(
        sa.text("SELECT id FROM vehicle_categories WHERE code = :code LIMIT 1"),
        {"code": CATEGORY_CODE},
    ).scalar_one_or_none()
    if not category_id:
        # Do not manufacture a vehicle category; the category seed migration owns it.
        return

    for city_code, _, _ in CITY_ROWS:
        already_configured = bind.execute(
            sa.text(
                """
                SELECT id FROM fare_rules
                WHERE category_id = :category_id
                  AND upper(city_code) = :city_code
                  AND is_active = TRUE
                LIMIT 1
                """
            ),
            {"category_id": category_id, "city_code": city_code},
        ).scalar_one_or_none()
        if already_configured:
            continue

        bind.execute(
            sa.text(
                """
                INSERT INTO fare_rules (
                    id, category_id, city_code, version,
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
                )
                VALUES (
                    :id, :category_id, :city_code, 1,
                    1000, 2000, 100, 3000, 0,
                    1.0, 0, 0, 0,
                    NULL, 0, 0,
                    0, 0, 0, 0,
                    TRUE, CURRENT_TIMESTAMP, NULL,
                    NULL, CURRENT_TIMESTAMP, 'ACTIVE',
                    NULL, NULL, 'Owner-approved initial standard e-rickshaw tariff'
                )
                """
            ),
            {
                "id": str(uuid4()),
                "category_id": category_id,
                "city_code": city_code,
            },
        )


def downgrade() -> None:
    # Tariffs and city settings are operational data and may have been edited
    # after deployment. Never delete or roll them back automatically.
    pass
