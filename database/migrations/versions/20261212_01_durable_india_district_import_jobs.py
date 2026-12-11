"""Persist uploaded India district imports for restart-safe background processing."""
from alembic import op
import sqlalchemy as sa

revision = "20261212_01"
down_revision = "20261211_01"
branch_labels = None
depends_on = None

TABLE = "india_district_import_jobs"
INDEXES = (
    ("ix_india_district_import_jobs_submitted_by", ["submitted_by"]),
    ("ix_india_district_import_jobs_status", ["status"]),
    ("ix_india_district_import_jobs_lease_expires_at", ["lease_expires_at"]),
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE not in set(inspector.get_table_names()):
        op.create_table(
            TABLE,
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

    inspector = sa.inspect(bind)
    existing_indexes = {item["name"] for item in inspector.get_indexes(TABLE)}
    for index_name, columns in INDEXES:
        if index_name not in existing_indexes:
            op.create_index(index_name, TABLE, columns)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE not in set(inspector.get_table_names()):
        return
    existing_indexes = {item["name"] for item in inspector.get_indexes(TABLE)}
    for index_name, _columns in reversed(INDEXES):
        if index_name in existing_indexes:
            op.drop_index(index_name, table_name=TABLE)
    op.drop_table(TABLE)
