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
        return None, None, [], []
    current_role = bind.execute(sa.text("SELECT current_user")).scalar_one()
    quote = bind.dialect.identifier_preparer.quote
    role_identifier = quote(current_role)
    existing_roles = set(
        bind.execute(
            sa.text(
                "SELECT rolname FROM pg_roles "
                "WHERE rolname IN ('anon', 'authenticated', 'service_role', 'supabase_admin')"
            )
        ).scalars()
    )
    quoted_client_roles = [quote(role) for role in _CLIENT_ROLES if role in existing_roles]

    # The Supabase dashboard/API can create objects as supabase_admin, while
    # application migrations use the current database role (postgres in prod).
    # Both owners must have safe defaults or new objects can regain client grants.
    default_owner_names = [current_role]
    if "supabase_admin" in existing_roles and "supabase_admin" != current_role:
        default_owner_names.append("supabase_admin")
    quoted_default_owners = [quote(role) for role in default_owner_names]
    return bind, role_identifier, quoted_client_roles, quoted_default_owners


def upgrade() -> None:
    bind, migration_role, client_roles, default_owner_roles = _postgres_context()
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
            f"REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public FROM {roles_sql}"
        )

        # Future tables, sequences and functions must be opt-in for every
        # role that creates objects in public (the app migration role and
        # Supabase's dashboard owner).
        for default_owner in default_owner_roles:
            op.execute(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} IN SCHEMA public "
                f"REVOKE ALL PRIVILEGES ON TABLES FROM {roles_sql}"
            )
            op.execute(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} IN SCHEMA public "
                f"REVOKE ALL PRIVILEGES ON SEQUENCES FROM {roles_sql}"
            )
            op.execute(
                f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} IN SCHEMA public "
                f"REVOKE ALL PRIVILEGES ON FUNCTIONS FROM {roles_sql}"
            )

    # PostgreSQL grants EXECUTE on new functions to PUBLIC by default. Revoke
    # this default for each owner rather than only for the Alembic role.
    op.execute("REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC")
    for default_owner in default_owner_roles:
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} "
            "REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
        )

    # Defense in depth: a missing/accidental future GRANT must not expose rows.
    # RLS is intentionally policy-free here because application data operations
    # are performed by the trusted FastAPI database owner, not client JWT roles.
    table_names = list(
        bind.execute(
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
    )
    quote = bind.dialect.identifier_preparer.quote

    # Do not accumulate ACCESS EXCLUSIVE locks across the schema while live
    # booking/dispatch transactions are active. Each ALTER TABLE is committed
    # independently, releasing its relation lock before the next table. This
    # also makes an interrupted retry safe: ENABLE ROW LEVEL SECURITY is
    # idempotent, and the Alembic version remains unchanged until completion.
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '5s'")
        try:
            for table_name in table_names:
                op.execute(
                    f"ALTER TABLE public.{quote(table_name)} ENABLE ROW LEVEL SECURITY"
                )
        finally:
            op.execute("RESET lock_timeout")


def downgrade() -> None:
    bind, migration_role, client_roles, default_owner_roles = _postgres_context()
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
        for default_owner in default_owner_roles:
            if default_owner == migration_role:
                # Restore the application owner's audited pre-migration defaults.
                op.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} IN SCHEMA public "
                    f"GRANT {table_privileges} ON TABLES TO {roles_sql}"
                )
            else:
                # Restore the audited Supabase dashboard-owner defaults so a
                # downgrade fully returns to the prior database ACL state.
                op.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} IN SCHEMA public "
                    f"GRANT ALL PRIVILEGES ON TABLES TO {roles_sql}"
                )
                op.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} IN SCHEMA public "
                    f"GRANT SELECT, UPDATE, USAGE ON SEQUENCES TO {roles_sql}"
                )
                op.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} IN SCHEMA public "
                    f"GRANT EXECUTE ON FUNCTIONS TO {roles_sql}"
                )

    op.execute("GRANT ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA public TO PUBLIC")
    for default_owner in default_owner_roles:
        op.execute(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {default_owner} "
            "GRANT EXECUTE ON FUNCTIONS TO PUBLIC"
        )
