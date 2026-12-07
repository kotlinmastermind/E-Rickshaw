"""Add auditable, two-person driver safety verification evidence.

Revision ID: 20261207_01
Revises: 20261206_01
Create Date: 2026-12-07

Revision 0001 creates the complete current ORM metadata on a fresh install.
Since DriverSafetyVerification is part of that metadata, its table and indexes
may already exist by the time this revision is reached. Existing installations
that predate the model still need this revision to create them.
"""
from alembic import op
import sqlalchemy as sa

revision = "20261207_01"
down_revision = "20261206_01"
branch_labels = None
depends_on = None

TABLE_NAME = "driver_safety_verifications"
INDEXES = (
    ("ix_driver_safety_verifications_driver_id", ["driver_id"], False, None),
    ("uq_driver_safety_verification_current_type", ["driver_id", "verification_type"], True, "is_current = true"),
    ("ix_driver_safety_verification_driver_status", ["driver_id", "status", "is_current"], False, None),
)


def _ensure_indexes() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {item["name"] for item in inspector.get_indexes(TABLE_NAME)}
    for name, columns, unique, predicate in INDEXES:
        if name in existing:
            continue
        kwargs = {"unique": unique}
        if predicate:
            kwargs["postgresql_where"] = sa.text(predicate)
            kwargs["sqlite_where"] = sa.text(predicate)
        op.create_index(name, TABLE_NAME, columns, **kwargs)


def upgrade() -> None:
    bind = op.get_bind()
    existing_tables = set(sa.inspect(bind).get_table_names())

    # On fresh databases revision 0001's Base.metadata.create_all() already
    # creates this table. On upgraded databases the table is absent and must be
    # created here. Index creation is checked separately for both paths.
    if TABLE_NAME not in existing_tables:
        op.create_table(
            TABLE_NAME,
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
            sa.CheckConstraint(
                "verification_type IN ('IDENTITY', 'BACKGROUND')",
                name="ck_driver_safety_verification_type",
            ),
            sa.CheckConstraint(
                "status IN ('PENDING_REVIEW', 'VERIFIED', 'REJECTED', 'REVOKED')",
                name="ck_driver_safety_verification_status",
            ),
        )

    _ensure_indexes()


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in set(inspector.get_table_names()):
        return

    existing_indexes = {item["name"] for item in inspector.get_indexes(TABLE_NAME)}
    for name, _, _, _ in reversed(INDEXES):
        if name in existing_indexes:
            op.drop_index(name, table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)
