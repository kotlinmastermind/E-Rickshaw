"""Seed the required standard e-rickshaw category for driver onboarding.

Revision ID: 20261205_01
Revises: 20261204_01
Create Date: 2026-12-05
"""
from alembic import op
import sqlalchemy as sa

revision = "20261205_01"
down_revision = "20261204_01"
branch_labels = None
depends_on = None

CATEGORY_ID = "76a886a1-64f7-47aa-a2a6-031adc60482c"
CATEGORY_CODE = "E_RICKSHAW_STANDARD"


def upgrade() -> None:
    bind = op.get_bind()
    if "vehicle_categories" not in set(sa.inspect(bind).get_table_names()):
        return
    bind.execute(
        sa.text("""
            INSERT INTO vehicle_categories
                (id, code, name, description, icon_url, capacity, is_active, sort_order,
                 photos_gallery_json, legroom_inches, quietness_db,
                 luggage_large_capacity, luggage_small_capacity, has_wifi,
                 has_massage_seats, has_champagne_cooler, has_reclining_seats,
                 is_electric, emissions_g_per_km, wheelchair_accessible,
                 step_free_height_cm, pet_friendly, child_seat_available,
                 available_colors_json, available_amenities_json, created_at, updated_at)
            VALUES
                (:id, :code, :name, :description, :icon_url, 4, TRUE, 1,
                 '[]', 40.0, 54.0, 1, 1, FALSE,
                 FALSE, FALSE, FALSE, TRUE, 0.0, FALSE,
                 38.0, FALSE, FALSE, '[]', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT (code) DO NOTHING
        """),
        {
            "id": CATEGORY_ID,
            "code": CATEGORY_CODE,
            "name": "Standard E-Rickshaw",
            "description": "Standard electric rickshaw for local passenger trips",
            "icon_url": "",
        },
    )


def downgrade() -> None:
    # Preserve categories once deployed; they may already be referenced by drivers or rides.
    pass
