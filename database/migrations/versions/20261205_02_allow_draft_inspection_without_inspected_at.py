"""Allow draft vehicle inspections to have no inspected_at timestamp.

Revision ID: 20261205_02
Revises: 20261205_01
Create Date: 2026-12-05

Older installations may have created driver_vehicle_inspections before revision
0007 was applied. Revision 0007 only added missing columns on an existing table;
it did not reconcile the nullability of an already-present inspected_at column.
A draft is not yet inspected, so NULL is the correct lifecycle value.
"""
from alembic import op
import sqlalchemy as sa


revision = "20261205_02"
down_revision = "20261205_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "driver_vehicle_inspections" not in set(inspector.get_table_names()):
        return

    columns = {column["name"]: column for column in inspector.get_columns("driver_vehicle_inspections")}
    inspected_at = columns.get("inspected_at")
    if inspected_at is None or inspected_at.get("nullable", True):
        return

    with op.batch_alter_table("driver_vehicle_inspections") as batch_op:
        batch_op.alter_column(
            "inspected_at",
            existing_type=inspected_at["type"],
            existing_nullable=False,
            nullable=True,
        )


def downgrade() -> None:
    # Do not restore NOT NULL: valid DRAFT rows intentionally have no inspected_at.
    pass
