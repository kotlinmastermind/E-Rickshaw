"""Seed least-privilege driver KYC reviewer RBAC and one-time admin invitations.

Revision ID: 20261212_05
Revises: 20261212_04
"""
from __future__ import annotations

import uuid
from alembic import op
import sqlalchemy as sa

revision = "20261212_05"
down_revision = "20261212_04"
branch_labels = None
depends_on = None

_ROLE_ID = "d0e5e1a6-65db-4e7e-bd62-cc77d9e74f91"
_PERMISSIONS = (
    ("admin.drivers.read", "Read driver roster and driver profile records", "Drivers"),
    ("admin.drivers.documents", "Read and review driver source documents and inspection records", "Drivers"),
    ("admin.drivers.safety_review", "Submit and independently review driver identity and police-clearance evidence", "Drivers"),
)


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "admin_invitations" not in tables:
        op.create_table(
            "admin_invitations",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_by", sa.String(length=36), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_admin_invitations_token_hash", "admin_invitations", ["token_hash"], unique=True)
        op.create_index("ix_admin_invitations_expires_at", "admin_invitations", ["expires_at"])

    # Revision 20261212_04 only enables RLS for tables that already exist.
    # This table is introduced afterwards, so lock it down in this migration.
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE public.admin_invitations ENABLE ROW LEVEL SECURITY")

    if not {"admin_permissions", "admin_roles", "admin_role_permissions", "admin_user_roles"}.issubset(tables):
        raise RuntimeError("Admin RBAC tables are missing; cannot provision KYC Reviewer permissions.")
    for key, description, category in _PERMISSIONS:
        bind.execute(sa.text("""
            INSERT INTO admin_permissions (id, permission_key, description, category)
            VALUES (:id, :key, :description, :category)
            ON CONFLICT (permission_key) DO UPDATE
            SET description = EXCLUDED.description, category = EXCLUDED.category
        """), {"id": str(uuid.uuid4()), "key": key, "description": description, "category": category})

    existing = bind.execute(sa.text("SELECT id, is_superuser FROM admin_roles WHERE name = 'KYC Reviewer'")).first()
    if existing and str(existing.id) != _ROLE_ID:
        raise RuntimeError("A KYC Reviewer role already exists with an unexpected ID; refusing to modify its permissions.")
    if existing and bool(existing.is_superuser):
        raise RuntimeError("KYC Reviewer role is marked superuser; refusing to grant or retain unrestricted access.")
    bind.execute(sa.text("""
        INSERT INTO admin_roles (id, name, description, is_superuser, created_by, created_at)
        VALUES (:id, 'KYC Reviewer', 'Least-privilege reviewer for driver source documents, identity and police-clearance evidence. No financial, user, dispatch, driver-approval or role-management access.', false, NULL, CURRENT_TIMESTAMP)
        ON CONFLICT (name) DO NOTHING
    """), {"id": _ROLE_ID})
    role_row = bind.execute(sa.text("SELECT id, is_superuser FROM admin_roles WHERE name = 'KYC Reviewer'")).one()
    role_id = role_row.id
    if str(role_id) != _ROLE_ID or bool(role_row.is_superuser):
        raise RuntimeError("KYC Reviewer role identity or privilege flag is unsafe; refusing to seed permissions.")
    # Make the role deterministic and fail closed: it receives exactly these keys.
    bind.execute(sa.text("DELETE FROM admin_role_permissions WHERE role_id = :role_id"), {"role_id": role_id})
    permission_ids = bind.execute(
        sa.text("SELECT id FROM admin_permissions WHERE permission_key IN :keys").bindparams(sa.bindparam("keys", expanding=True)),
        {"keys": [row[0] for row in _PERMISSIONS]},
    ).scalars().all()
    for permission_id in permission_ids:
        bind.execute(sa.text("""
            INSERT INTO admin_role_permissions (id, role_id, permission_id)
            VALUES (:id, :role_id, :permission_id)
        """), {"id": str(uuid.uuid4()), "role_id": role_id, "permission_id": permission_id})


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "admin_roles" in tables:
        role_id = bind.execute(sa.text("SELECT id FROM admin_roles WHERE id = :id AND name = 'KYC Reviewer' AND is_superuser = false"), {"id": _ROLE_ID}).scalar()
        if role_id:
            assigned = bind.execute(sa.text("SELECT count(*) FROM admin_user_roles WHERE role_id = :id"), {"id": role_id}).scalar_one()
            if assigned:
                raise RuntimeError("Cannot remove KYC Reviewer role while administrators are assigned.")
            bind.execute(sa.text("DELETE FROM admin_role_permissions WHERE role_id = :id"), {"id": role_id})
            bind.execute(sa.text("DELETE FROM admin_roles WHERE id = :id"), {"id": role_id})
    if "admin_permissions" in tables:
        bind.execute(sa.text("DELETE FROM admin_permissions WHERE permission_key IN ('admin.drivers.read', 'admin.drivers.documents', 'admin.drivers.safety_review') AND id NOT IN (SELECT permission_id FROM admin_role_permissions)"))
    if "admin_invitations" in tables:
        op.drop_index("ix_admin_invitations_expires_at", table_name="admin_invitations")
        op.drop_index("ix_admin_invitations_token_hash", table_name="admin_invitations")
        op.drop_table("admin_invitations")
