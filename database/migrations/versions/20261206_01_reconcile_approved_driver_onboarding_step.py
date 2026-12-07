"""Reconcile onboarding state for already-approved drivers.

Revision ID: 20261206_01
Revises: 20261205_02
Create Date: 2026-12-06

Admin approval alone is not sufficient for duty eligibility. Older approval flows
updated approval_status without completing independent identity and
background checks. This backfill moves approved profiles to FINAL_REVIEW until
all mandatory safety gates have been verified.
"""
from alembic import op
import sqlalchemy as sa


revision = "20261206_01"
down_revision = "20261205_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE driver_profiles
            SET onboarding_step = 'FINAL_REVIEW'
            WHERE upper(trim(coalesce(approval_status, ''))) = 'APPROVED'
              AND upper(trim(coalesce(onboarding_step, ''))) <> 'FINAL_REVIEW'
            """
        )
    )


def downgrade() -> None:
    # The prior per-driver onboarding values cannot be reconstructed safely.
    # Keep the corrected terminal state rather than demoting approved drivers.
    pass
