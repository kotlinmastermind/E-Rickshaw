"""Provision a least-privilege commission reviewer role.

Revision ID: 20261215_01
Revises: 20261214_01
"""
from __future__ import annotations

import uuid

from alembic import op
import sqlalchemy as sa

revision = "20261215_01"
down_revision = "20261214_01"
branch_labels = None
depends_on = None

_ROLE_ID = "2b5f89d4-2f1e-4de9-bc2a-113a4c756f8e"
_PERMISSION_KEY = "admin.finance.commissions.review"


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    required = {"admin_permissions", "admin_roles", "admin_role_permissions", "admin_user_roles"}
    if not required.issubset(tables):
        raise RuntimeError("Admin RBAC tables are missing; cannot provision Commission Reviewer.")

    bind.execute(
        sa.text(
            """
            INSERT INTO admin_permissions (id, permission_key, description, category)
            VALUES (:id, :key, :description, :category)
            ON CONFLICT (permission_key) DO UPDATE
            SET description = EXCLUDED.description, category = EXCLUDED.category
            """
        ),
        {
            "id": str(uuid.uuid4()),
            "key": _PERMISSION_KEY,
            "description": "Read category commission versions and independently approve or reject pending commission drafts. Cannot create commission rates or access other finance-management operations.",
            "category": "Finance",
        },
    )

    existing = bind.execute(
        sa.text("SELECT id, is_superuser FROM admin_roles WHERE name = 'Commission Reviewer'")
    ).first()
    if existing and str(existing.id) != _ROLE_ID:
        raise RuntimeError("A Commission Reviewer role exists with an unexpected ID; refusing to modify it.")
    if existing and bool(existing.is_superuser):
        raise RuntimeError("Commission Reviewer is marked superuser; refusing to retain unrestricted access.")

    bind.execute(
        sa.text(
            """
            INSERT INTO admin_roles (id, name, description, is_superuser, created_by, created_at)
            VALUES (
                :id,
                'Commission Reviewer',
                'Least-privilege reviewer for category-wise platform commission drafts. Can read and independently approve/reject commission versions; cannot create rates or manage other finance operations.',
                false,
                NULL,
                CURRENT_TIMESTAMP
            )
            ON CONFLICT (name) DO NOTHING
            """
        ),
        {"id": _ROLE_ID},
    )
    role = bind.execute(
        sa.text("SELECT id, is_superuser FROM admin_roles WHERE name = 'Commission Reviewer'")
    ).one()
    if str(role.id) != _ROLE_ID or bool(role.is_superuser):
        raise RuntimeError("Commission Reviewer role identity or privilege flag is unsafe.")

    bind.execute(
        sa.text("DELETE FROM admin_role_permissions WHERE role_id = :role_id"),
        {"role_id": _ROLE_ID},
    )
    permission_id = bind.execute(
        sa.text("SELECT id FROM admin_permissions WHERE permission_key = :key"),
        {"key": _PERMISSION_KEY},
    ).scalar_one()
    bind.execute(
        sa.text(
            """
            INSERT INTO admin_role_permissions (id, role_id, permission_id)
            VALUES (:id, :role_id, :permission_id)
            """
        ),
        {"id": str(uuid.uuid4()), "role_id": _ROLE_ID, "permission_id": permission_id},
    )


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if not {"admin_roles", "admin_role_permissions", "admin_user_roles", "admin_permissions"}.issubset(tables):
        return

    role_id = bind.execute(
        sa.text(
            "SELECT id FROM admin_roles WHERE id = :id "
            "AND name = 'Commission Reviewer' AND is_superuser = false"
        ),
        {"id": _ROLE_ID},
    ).scalar()
    if role_id:
        assigned = bind.execute(
            sa.text("SELECT count(*) FROM admin_user_roles WHERE role_id = :id"),
            {"id": _ROLE_ID},
        ).scalar_one()
        if assigned:
            raise RuntimeError("Cannot remove Commission Reviewer role while administrators are assigned.")
        bind.execute(
            sa.text("DELETE FROM admin_role_permissions WHERE role_id = :id"),
            {"id": _ROLE_ID},
        )
        bind.execute(
            sa.text("DELETE FROM admin_roles WHERE id = :id"),
            {"id": _ROLE_ID},
        )

    permission_id = bind.execute(
        sa.text("SELECT id FROM admin_permissions WHERE permission_key = :key"),
        {"key": _PERMISSION_KEY},
    ).scalar()
    if permission_id:
        assigned_permission = bind.execute(
            sa.text("SELECT count(*) FROM admin_role_permissions WHERE permission_id = :id"),
            {"id": permission_id},
        ).scalar_one()
        if not assigned_permission:
            bind.execute(
                sa.text("DELETE FROM admin_permissions WHERE id = :id"),
                {"id": permission_id},
            )

