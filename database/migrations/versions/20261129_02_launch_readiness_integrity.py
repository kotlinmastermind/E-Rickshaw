"""Align geofence_zones.city_code default removal and expanded driver ledger idempotency categories.

Revision ID: 20261129_02
Revises: 20261129_01
Create Date: 2026-11-29
"""
from alembic import op
import sqlalchemy as sa


revision = "20261129_02"
down_revision = "20261129_01"
branch_labels = None
depends_on = None

_NEW_WHERE = (
    "category IN ("
    "'TRIP_EARNING', 'CASH_TRIP_EARNING', 'PAYOUT_HOLD', 'PAYOUT_RETRY_HOLD', "
    "'PAYOUT_REVERSAL', 'COMMISSION', 'COMMISSION_RECEIVABLE', 'COMMISSION_PAYABLE', "
    "'COMMISSION_SETTLEMENT', 'INCENTIVE_BONUS'"
    ") AND reference_id IS NOT NULL"
)
_OLD_WHERE = (
    "category IN ('TRIP_EARNING', 'PAYOUT_HOLD', 'PAYOUT_REVERSAL', 'COMMISSION', 'COMMISSION_SETTLEMENT') "
    "AND reference_id IS NOT NULL"
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Remove implicit DELHI_NCR default on geofence_zones.city_code when present (PostgreSQL)
    if bind.dialect.name != "sqlite":
        cols = {c["name"]: c for c in inspector.get_columns("geofence_zones")}
        city_col = cols.get("city_code")
        if city_col and city_col.get("default") is not None:
            op.alter_column(
                "geofence_zones",
                "city_code",
                existing_type=sa.String(length=32),
                nullable=True,
                server_default=None,
            )

    # 2. Expand partial unique ledger index to guard cash earnings, commissions, retry holds & incentives
    existing_indexes = {item["name"] for item in inspector.get_indexes("driver_ledger_entries")}
    if "ix_driver_ledger_unique_category_ref" in existing_indexes:
        op.drop_index("ix_driver_ledger_unique_category_ref", table_name="driver_ledger_entries")
    op.create_index(
        "ix_driver_ledger_unique_category_ref",
        "driver_ledger_entries",
        ["driver_id", "category", "reference_id"],
        unique=True,
        postgresql_where=sa.text(_NEW_WHERE),
        sqlite_where=sa.text(_NEW_WHERE),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    existing_indexes = {item["name"] for item in inspector.get_indexes("driver_ledger_entries")}
    if "ix_driver_ledger_unique_category_ref" in existing_indexes:
        op.drop_index("ix_driver_ledger_unique_category_ref", table_name="driver_ledger_entries")
    op.create_index(
        "ix_driver_ledger_unique_category_ref",
        "driver_ledger_entries",
        ["driver_id", "category", "reference_id"],
        unique=True,
        postgresql_where=sa.text(_OLD_WHERE),
        sqlite_where=sa.text(_OLD_WHERE),
    )

    if bind.dialect.name != "sqlite":
        cols = {c["name"]: c for c in inspector.get_columns("geofence_zones")}
        city_col = cols.get("city_code")
        if city_col and city_col.get("default") is None:
            op.alter_column(
                "geofence_zones",
                "city_code",
                existing_type=sa.String(length=32),
                nullable=True,
                server_default=sa.text("'DELHI_NCR'"),
            )
