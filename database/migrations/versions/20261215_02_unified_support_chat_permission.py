"""Provision least-privilege support inbox access for administrator accounts.

Revision ID: 20261215_02
Revises: 20261215_01
"""
from __future__ import annotations

import uuid

from alembic import op
import sqlalchemy as sa

revision = "20261215_02"
down_revision = "20261215_01"
branch_labels = None
depends_on = None

_ROLE_ID = "4b9342b0-cad2-42fb-9c87-5c1a77570f29"
_PERMISSION_KEY = "admin.support.manage"


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    required = {"users", "admin_permissions", "admin_roles", "admin_role_permissions", "admin_user_roles"}
    if not required.issubset(tables):
        raise RuntimeError("Admin RBAC tables are missing; cannot provision Support Administrator access.")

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
            "description": "Read Customer and Driver support conversations, reply to tickets, add internal notes, and update support ticket status.",
            "category": "Support",
        },
    )

    existing = bind.execute(
        sa.text("SELECT id, is_superuser FROM admin_roles WHERE name = 'Support Administrator'")
    ).first()
    if existing and str(existing.id) != _ROLE_ID:
        raise RuntimeError("A Support Administrator role exists with an unexpected ID; refusing to alter its permissions.")
    if existing and bool(existing.is_superuser):
        raise RuntimeError("Support Administrator is marked superuser; refusing to retain unrestricted access.")

    bind.execute(
        sa.text(
            """
            INSERT INTO admin_roles (id, name, description, is_superuser, created_by, created_at)
            VALUES (
                :id,
                'Support Administrator',
                'Least-privilege support desk role. Can read and reply to Customer and Driver helpdesk conversations, add internal notes, and update support ticket status. No financial, dispatch, KYC or role-management access.',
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
        sa.text("SELECT id, is_superuser FROM admin_roles WHERE name = 'Support Administrator'")
    ).one()
    if str(role.id) != _ROLE_ID or bool(role.is_superuser):
        raise RuntimeError("Support Administrator role identity or privilege flag is unsafe.")

    permission_id = bind.execute(
        sa.text("SELECT id FROM admin_permissions WHERE permission_key = :key"),
        {"key": _PERMISSION_KEY},
    ).scalar_one()
    bind.execute(
        sa.text(
            """
            INSERT INTO admin_role_permissions (id, role_id, permission_id)
            VALUES (:id, :role_id, :permission_id)
            ON CONFLICT DO NOTHING
            """
        ),
        {"id": str(uuid.uuid4()), "role_id": _ROLE_ID, "permission_id": permission_id},
    )

    # Attach this isolated support role to every active regular Admin account.
    # Existing role assignments are preserved; Super Admin continues to use the
    # existing global-superuser path after MFA/session validation.
    admins = bind.execute(
        sa.text("SELECT id FROM users WHERE lower(role) = 'admin' AND is_active = true")
    ).scalars().all()
    for user_id in admins:
        bind.execute(
            sa.text(
                """
                INSERT INTO admin_user_roles (id, user_id, role_id, assigned_by, assigned_at)
                VALUES (:id, :user_id, :role_id, NULL, CURRENT_TIMESTAMP)
                ON CONFLICT (user_id, role_id) DO NOTHING
                """
            ),
            {"id": str(uuid.uuid4()), "user_id": user_id, "role_id": _ROLE_ID},
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if not {"admin_roles", "admin_role_permissions", "admin_user_roles", "admin_permissions"}.issubset(tables):
        return

    role_id = bind.execute(
        sa.text(
            "SELECT id FROM admin_roles WHERE id = :id "
            "AND name = 'Support Administrator' AND is_superuser = false"
        ),
        {"id": _ROLE_ID},
    ).scalar()
    if role_id:
        bind.execute(sa.text("DELETE FROM admin_user_roles WHERE role_id = :id"), {"id": role_id})
        bind.execute(sa.text("DELETE FROM admin_role_permissions WHERE role_id = :id"), {"id": role_id})
        bind.execute(sa.text("DELETE FROM admin_roles WHERE id = :id"), {"id": role_id})

    permission_id = bind.execute(
        sa.text("SELECT id FROM admin_permissions WHERE permission_key = :key"),
        {"key": _PERMISSION_KEY},
    ).scalar()
    if permission_id:
        assigned = bind.execute(
            sa.text("SELECT count(*) FROM admin_role_permissions WHERE permission_id = :id"),
            {"id": permission_id},
        ).scalar_one()
        if not assigned:
            bind.execute(sa.text("DELETE FROM admin_permissions WHERE id = :id"), {"id": permission_id})
