"""relax payments.customer_id nullable for wallet topups and gift card purchases

Revision ID: 20261202_01
Revises: 20261130_01
Create Date: 2026-12-02 11:48:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "20261202_01"
down_revision = "20261130_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "payments" not in set(inspector.get_table_names()):
        return

    cols = {c["name"]: c for c in inspector.get_columns("payments")}
    with op.batch_alter_table("payments", schema=None) as batch_op:
        if "customer_id" in cols and not cols["customer_id"].get("nullable", True):
            batch_op.alter_column(
                "customer_id",
                existing_type=sa.String(length=36),
                nullable=True,
            )
        if "ride_id" in cols and not cols["ride_id"].get("nullable", True):
            batch_op.alter_column(
                "ride_id",
                existing_type=sa.String(length=36),
                nullable=True,
            )


def downgrade() -> None:
    # Keep customer_id and ride_id nullable on downgrade so existing wallet/gift-card rows stay valid.
    pass
