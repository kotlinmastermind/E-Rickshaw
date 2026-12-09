"""Add explicit draft/review/approval/activation governance to service areas.

Revision ID: 20261209_02
Revises: 20261209_01
Create Date: 2026-12-09
"""
from alembic import op
import sqlalchemy as sa

revision = "20261209_02"
down_revision = "20261209_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "geofence_zones" not in set(inspector.get_table_names()):
        return
    columns = {item["name"] for item in inspector.get_columns("geofence_zones")}
    additions = (
        sa.Column("workflow_status", sa.String(length=20), nullable=False, server_default="ACTIVE"),
        sa.Column("submitted_by", sa.String(length=36), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by", sa.String(length=36), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approval_reason", sa.Text(), nullable=True),
    )
    with op.batch_alter_table("geofence_zones") as batch_op:
        for column in additions:
            if column.name not in columns:
                batch_op.add_column(column)
    bind.execute(sa.text(
        "UPDATE geofence_zones SET workflow_status = CASE "
        "WHEN zone_type = 'SERVICE_AREA' AND is_active = FALSE THEN 'DRAFT' "
        "WHEN is_active = TRUE THEN 'ACTIVE' ELSE 'INACTIVE' END"
    ))
    inspector = sa.inspect(bind)
    indexes = {item.get("name") for item in inspector.get_indexes("geofence_zones")}
    if "ix_geofence_zones_workflow_status" not in indexes:
        op.create_index("ix_geofence_zones_workflow_status", "geofence_zones", ["workflow_status"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "geofence_zones" not in set(inspector.get_table_names()):
        return
    indexes = {item.get("name") for item in inspector.get_indexes("geofence_zones")}
    if "ix_geofence_zones_workflow_status" in indexes:
        op.drop_index("ix_geofence_zones_workflow_status", table_name="geofence_zones")
    columns = {item["name"] for item in inspector.get_columns("geofence_zones")}
    with op.batch_alter_table("geofence_zones") as batch_op:
        for name in ("approval_reason", "reviewed_at", "reviewed_by", "submitted_at", "submitted_by", "workflow_status"):
            if name in columns:
                batch_op.drop_column(name)
