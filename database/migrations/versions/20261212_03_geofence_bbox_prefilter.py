"""Add bounding-box columns and spatial prefilter index on geofence_zones.

Revision ID: 20261212_03
Revises: 20261212_02
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261212_03"
down_revision = "20261212_02"
branch_labels = None
depends_on = None

_BBOX_COLUMNS = ("bbox_min_lat", "bbox_max_lat", "bbox_min_lng", "bbox_max_lng")


def _dialect_schema_prefix() -> str:
    return "public." if op.get_bind().dialect.name == "postgresql" else ""


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "geofence_zones" not in set(inspector.get_table_names()):
        return

    existing_cols = {col["name"] for col in inspector.get_columns("geofence_zones")}
    for col_name in _BBOX_COLUMNS:
        if col_name not in existing_cols:
            op.add_column("geofence_zones", sa.Column(col_name, sa.Float(), nullable=True))

    schema = _dialect_schema_prefix()
    op.execute(f"""
        CREATE INDEX IF NOT EXISTS ix_geofence_zones_type_bbox
        ON {schema}geofence_zones (zone_type, bbox_min_lat, bbox_max_lat, bbox_min_lng, bbox_max_lng)
    """)

    # Backfill bounding boxes in small keyset batches so low-memory containers stay bounded.
    from backend.application.services.geofence_geometry import extract_geometry_bbox

    last_id = ""
    batch_size = 20
    while True:
        rows = bind.execute(
            sa.text(
                f"SELECT id, coordinates_json FROM {schema}geofence_zones "
                "WHERE bbox_min_lat IS NULL AND id > :last_id "
                "ORDER BY id LIMIT :limit"
            ),
            {"last_id": last_id, "limit": batch_size},
        ).fetchall()
        if not rows:
            break
        updates = []
        for row_id, coords_json in rows:
            last_id = str(row_id)
            bbox = extract_geometry_bbox(coords_json)
            if bbox is not None:
                updates.append({
                    "id": row_id,
                    "min_lat": bbox[0],
                    "max_lat": bbox[1],
                    "min_lng": bbox[2],
                    "max_lng": bbox[3],
                })
        if updates:
            bind.execute(
                sa.text(
                    f"UPDATE {schema}geofence_zones "
                    "SET bbox_min_lat = :min_lat, bbox_max_lat = :max_lat, "
                    "bbox_min_lng = :min_lng, bbox_max_lng = :max_lng "
                    "WHERE id = :id"
                ),
                updates,
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "geofence_zones" not in set(inspector.get_table_names()):
        return

    schema = _dialect_schema_prefix()
    op.execute(f"DROP INDEX IF EXISTS {schema}ix_geofence_zones_type_bbox")

    existing_cols = {col["name"] for col in inspector.get_columns("geofence_zones")}
    with op.batch_alter_table("geofence_zones") as batch_op:
        for col_name in reversed(_BBOX_COLUMNS):
            if col_name in existing_cols:
                batch_op.drop_column(col_name)
