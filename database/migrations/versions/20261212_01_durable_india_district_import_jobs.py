"""Persist uploaded India district imports for restart-safe background processing."""
from alembic import op
import sqlalchemy as sa

revision = "20261212_01"
down_revision = "20261211_01"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table(
        "india_district_import_jobs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("submitted_by", sa.String(length=36), nullable=False),
        sa.Column("source_filename", sa.String(length=255), nullable=False),
        sa.Column("payload_gzip", sa.LargeBinary(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="QUEUED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
    )
    op.create_index("ix_india_district_import_jobs_submitted_by", "india_district_import_jobs", ["submitted_by"])
    op.create_index("ix_india_district_import_jobs_status", "india_district_import_jobs", ["status"])
    op.create_index("ix_india_district_import_jobs_lease_expires_at", "india_district_import_jobs", ["lease_expires_at"])

def downgrade() -> None:
    op.drop_index("ix_india_district_import_jobs_lease_expires_at", table_name="india_district_import_jobs")
    op.drop_index("ix_india_district_import_jobs_status", table_name="india_district_import_jobs")
    op.drop_index("ix_india_district_import_jobs_submitted_by", table_name="india_district_import_jobs")
    op.drop_table("india_district_import_jobs")
