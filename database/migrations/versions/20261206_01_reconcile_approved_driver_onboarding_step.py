"""Reconcile onboarding state for already-approved drivers.

Revision ID: 20261206_01
Revises: 20261205_02
Create Date: 2026-12-06

Admin approval is the terminal platform-onboarding state. Older approval flows
updated approval_status but left onboarding_step at DOCUMENTS_PENDING. This
backfill aligns existing approved profiles with the state returned by the
onboarding overview service without manufacturing identity or background-check
verification.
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
            SET onboarding_step = 'ACTIVE'
            WHERE upper(trim(coalesce(approval_status, ''))) = 'APPROVED'
              AND upper(trim(coalesce(onboarding_step, ''))) <> 'ACTIVE'
            """
        )
    )


def downgrade() -> None:
    # The prior per-driver onboarding values cannot be reconstructed safely.
    # Keep the corrected terminal state rather than demoting approved drivers.
    pass
