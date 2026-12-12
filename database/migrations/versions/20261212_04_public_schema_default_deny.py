"""Lock down the public schema for the FastAPI-only database access model.

The Android apps and Admin SPA use the FastAPI API; Supabase keys are used by
server-side Storage integrations, not for direct public-schema table access.
The database owner used by Alembic/FastAPI remains unaffected by RLS.
"""
from alembic import op
import sqlalchemy as sa


revision = "20261212_04"
down_revision = "20261212_03"
branch_labels = None
depends_on = None

_CLIENT_ROLES = ("anon", "authenticated", "service_role")
_BASELINE_RLS_TABLES = {"users", "support_ticket_escalation_logs"}


def _postgres_context():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return None, None, []
    current_role = bind.execute(sa.text("SELECT current_user")).scalar_one()
    quote = bind.dialect.identifier_preparer.quote
    role_identifier = quote(current_role)
    existing_roles = set(
        bind.execute(
            sa.text(
                "SELECT rolname FROM pg_roles "
                "WHERE rolname IN ('anon', 'authenticated', 'service_role')"
            )
        ).scalars()
    )
    quoted_client_roles = [quote(role) for role in _CLIENT_ROLES if role in existing_roles]
    return bind, role_identifier, quoted_client_roles


def upgrade() -> None:
    bind, migration_role, client_roles = _postgres_context()
    if bind is None:
        return

    if client_roles:
        roles_sql = ", ".join(client_roles)

        # No mobile or browser client accesses business tables directly. Keep all
        # public-schema data access behind authenticated FastAPI endpoints.
        op.execute(
            f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {roles_sql}"
        )
        op.execute(
            f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM {roles_sql}"
        )
        op.execute(
            f"REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public FROM {roles_sql}"
        )

        # Future objects created by the migration/database owner must be opt-in.
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} IN SCHEMA public "
            f"REVOKE ALL PRIVILEGES ON TABLES FROM {roles_sql}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} IN SCHEMA public "
            f"REVOKE ALL PRIVILEGES ON SEQUENCES FROM {roles_sql}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} IN SCHEMA public "
            f"REVOKE ALL PRIVILEGES ON FUNCTIONS FROM {roles_sql}"
        )

    # PostgreSQL grants EXECUTE on new functions to PUBLIC by default. The
    # platform has no Supabase RPC business API; future routines need explicit
    # grants after an access review. This default is global for this owner role.
    op.execute("REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} "
        "REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
    )

    # Defense in depth: a missing/accidental future GRANT must not expose rows.
    # RLS is intentionally policy-free here because application data operations
    # are performed by the trusted FastAPI database owner, not client JWT roles.
    table_names = bind.execute(
        sa.text(
            """
            SELECT c.relname
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p')
            ORDER BY c.relname
            """
        )
    ).scalars()
    quote = bind.dialect.identifier_preparer.quote
    for table_name in table_names:
        op.execute(
            f"ALTER TABLE public.{quote(table_name)} ENABLE ROW LEVEL SECURITY"
        )


def downgrade() -> None:
    bind, migration_role, client_roles = _postgres_context()
    if bind is None:
        return

    # Restore the two tables that had RLS enabled before this migration and
    # disable it on the remainder of the prior public-schema table set.
    table_names = bind.execute(
        sa.text(
            """
            SELECT c.relname
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p')
            ORDER BY c.relname
            """
        )
    ).scalars()
    quote = bind.dialect.identifier_preparer.quote
    for table_name in table_names:
        if table_name not in _BASELINE_RLS_TABLES:
            op.execute(
                f"ALTER TABLE public.{quote(table_name)} DISABLE ROW LEVEL SECURITY"
            )

    if client_roles:
        roles_sql = ", ".join(client_roles)
        version_num = int(
            bind.execute(sa.text("SELECT current_setting('server_version_num')")).scalar_one()
        )
        table_privileges = "TRUNCATE, REFERENCES, TRIGGER"
        if version_num >= 170000:
            table_privileges += ", MAINTAIN"

        op.execute(
            f"GRANT {table_privileges} ON ALL TABLES IN SCHEMA public TO {roles_sql}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} IN SCHEMA public "
            f"GRANT {table_privileges} ON TABLES TO {roles_sql}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} IN SCHEMA public "
            f"GRANT ALL PRIVILEGES ON SEQUENCES TO {roles_sql}"
        )
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} IN SCHEMA public "
            f"GRANT EXECUTE ON FUNCTIONS TO {roles_sql}"
        )

    op.execute("GRANT ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public TO PUBLIC")
    op.execute(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {migration_role} "
        "GRANT EXECUTE ON FUNCTIONS TO PUBLIC"
    )
