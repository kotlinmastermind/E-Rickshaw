"""Provision a dedicated read-only login for complete application-schema backups.

The role intentionally has no password after migration. Provision its password
out of band in Supabase, then place the resulting TLS connection URL only in
the matching GitHub Environment secret. The role bypasses RLS because all
public application tables are intentionally RLS-enabled with no client policies,
but receives SELECT-only object privileges and a read-only session default.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261229_01"
down_revision = "20261220_01"
branch_labels = None
depends_on = None

_ROLE_NAME = "vaisentra_backup_reader"
_CONNECTION_LIMIT = 2


def _role_identifier(bind) -> str:
    return bind.dialect.identifier_preparer.quote(_ROLE_NAME)


def _load_role(bind):
    return bind.execute(
        sa.text(
            """
            SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                   rolbypassrls, rolinherit, rolconnlimit
            FROM pg_roles
            WHERE rolname = :role_name
            """
        ),
        {"role_name": _ROLE_NAME},
    ).mappings().first()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    role = _role_identifier(bind)
    current_user = bind.execute(sa.text("SELECT current_user")).scalar_one()
    owner = bind.dialect.identifier_preparer.quote(current_user)
    database_name = bind.execute(sa.text("SELECT current_database()")).scalar_one()
    database = bind.dialect.identifier_preparer.quote(database_name)

    existing = _load_role(bind)
    if existing is None:
        # PASSWORD NULL means the login cannot authenticate until an owner
        # provisions a unique password out of band. Never embed a secret in
        # a migration, GitHub commit, Render environment or application log.
        op.execute(
            f"CREATE ROLE {role} WITH LOGIN PASSWORD NULL "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT BYPASSRLS "
            f"CONNECTION LIMIT {_CONNECTION_LIMIT}"
        )
    else:
        if (
            bool(existing["rolsuper"])
            or bool(existing["rolcreatedb"])
            or bool(existing["rolcreaterole"])
            or not bool(existing["rolbypassrls"])
            or bool(existing["rolinherit"])
            or int(existing["rolconnlimit"] or -1) != _CONNECTION_LIMIT
        ):
            raise RuntimeError(
                "Existing vaisentra_backup_reader role has unexpected privilege attributes; "
                "refusing to change its BYPASSRLS or role-membership configuration."
            )
        # Supabase's admin layer can create a BYPASSRLS role but does not let
        # the postgres migration role re-ALTER that protected attribute.
        # Only restore LOGIN after our own downgrade has set NOLOGIN.
        if not bool(existing["rolcanlogin"]):
            op.execute(f"ALTER ROLE {role} LOGIN")

    # PostgreSQL grants the role creator an administrator-only membership
    # in a newly created role (ADMIN OPTION, but no INHERIT or SET ROLE).
    # Supabase may record supabase_admin as grantor while postgres is the member.
    # Permit only that single controlled admin relation; any other relationship
    # would let the backup identity inherit or acquire unrelated privileges.
    unexpected_memberships = bind.execute(
        sa.text(
            """
            SELECT count(*)
            FROM pg_auth_members AS membership
            JOIN pg_roles AS target_role ON target_role.oid = membership.roleid
            JOIN pg_roles AS member_role ON member_role.oid = membership.member
            JOIN pg_roles AS grantor_role ON grantor_role.oid = membership.grantor
            WHERE (target_role.rolname = :role_name OR member_role.rolname = :role_name)
              AND NOT (
                target_role.rolname = :role_name
                AND member_role.rolname = :current_user
                AND membership.admin_option
                AND NOT membership.inherit_option
                AND NOT membership.set_option
                AND grantor_role.rolname IN (:current_user, 'supabase_admin')
              )
            """
        ),
        {"role_name": _ROLE_NAME, "current_user": current_user},
    ).scalar_one()
    if int(unexpected_memberships or 0) != 0:
        raise RuntimeError(
            "Backup role has an unexpected membership; only the database administrator's "
            "non-inheriting, non-settable ADMIN OPTION membership is permitted."
        )

    # pg_dump is a read operation. Keep this role read-only by default to
    # protect against accidental writes if the credential is used elsewhere.
    op.execute(f"ALTER ROLE {role} SET default_transaction_read_only = on")

    op.execute(f"GRANT CONNECT ON DATABASE {database} TO {role}")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
    op.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {role}")
    op.execute(f"GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}")

    # All 202 current Production public tables are owned by the postgres role.
    # Match future Alembic-created tables/sequences owned by the migration role.
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA public "
        f"GRANT SELECT ON TABLES TO {role}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA public "
        f"GRANT SELECT ON SEQUENCES TO {role}"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    existing = _load_role(bind)
    if existing is None:
        return

    role = _role_identifier(bind)
    current_user = bind.execute(sa.text("SELECT current_user")).scalar_one()
    owner = bind.dialect.identifier_preparer.quote(current_user)
    database_name = bind.execute(sa.text("SELECT current_database()")).scalar_one()
    database = bind.dialect.identifier_preparer.quote(database_name)

    # B608 is suppressed only here: role/owner identifiers are quoted by SQLAlchemy's
    # PostgreSQL IdentifierPreparer before interpolation; no user input enters SQL.
    op.execute(f"REVOKE SELECT ON ALL TABLES IN SCHEMA public FROM {role}")  # nosec B608
    op.execute(f"REVOKE SELECT ON ALL SEQUENCES IN SCHEMA public FROM {role}")  # nosec B608
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {role}")
    op.execute(f"REVOKE CONNECT ON DATABASE {database} FROM {role}")
    # B608 suppressions below are limited to dynamic identifiers that have been
    # quoted with SQLAlchemy's PostgreSQL IdentifierPreparer.
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA public "  # nosec B608
        f"REVOKE SELECT ON TABLES FROM {role}"
    )
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA public "  # nosec B608
        f"REVOKE SELECT ON SEQUENCES FROM {role}"
    )
    # Keep the role record for safe re-upgrade, but remove its ability to log in
    # and clear any credential that an owner may have provisioned.
    op.execute(f"ALTER ROLE {role} NOLOGIN PASSWORD NULL")
    op.execute(f"ALTER ROLE {role} RESET default_transaction_read_only")
