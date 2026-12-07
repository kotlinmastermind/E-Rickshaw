"""Add auditable, two-person driver safety verification evidence.

Revision ID: 20261207_01
Revises: 20261206_01
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa

revision = "20261207_01"
down_revision = "20261206_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "driver_safety_verifications",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("driver_id", sa.String(length=36), sa.ForeignKey("driver_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("verification_type", sa.String(length=24), nullable=False),
        sa.Column("verification_method", sa.String(length=48), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING_REVIEW"),
        sa.Column("evidence_document_id", sa.String(length=36), sa.ForeignKey("driver_documents.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("evidence_reference", sa.String(length=128), nullable=False),
        sa.Column("issuing_authority", sa.String(length=160), nullable=True),
        sa.Column("evidence_issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_by", sa.String(length=36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reviewed_by", sa.String(length=36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_notes", sa.Text(), nullable=True),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("verification_type IN ('IDENTITY', 'BACKGROUND')", name="ck_driver_safety_verification_type"),
        sa.CheckConstraint("status IN ('PENDING_REVIEW', 'VERIFIED', 'REJECTED', 'REVOKED')", name="ck_driver_safety_verification_status"),
    )
    op.create_index("ix_driver_safety_verifications_driver_id", "driver_safety_verifications", ["driver_id"])
    op.create_index("uq_driver_safety_verification_current_type", "driver_safety_verifications", ["driver_id", "verification_type"], unique=True, postgresql_where=sa.text("is_current = true"), sqlite_where=sa.text("is_current = 1"))
    op.create_index("ix_driver_safety_verification_driver_status", "driver_safety_verifications", ["driver_id", "status", "is_current"])


def downgrade() -> None:
    op.drop_index("ix_driver_safety_verification_driver_status", table_name="driver_safety_verifications")
    op.drop_index("uq_driver_safety_verification_current_type", table_name="driver_safety_verifications")
    op.drop_index("ix_driver_safety_verifications_driver_id", table_name="driver_safety_verifications")
    op.drop_table("driver_safety_verifications")
