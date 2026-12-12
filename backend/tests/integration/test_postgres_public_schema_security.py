"""PostgreSQL integration tests for the public-schema default-deny migration."""
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL or not POSTGRES_TEST_URL.startswith("postgresql"),
    reason="A dedicated PostgreSQL integration database is required.",
)


@pytest.mark.asyncio
async def test_public_schema_tables_have_rls_and_no_supabase_client_grants():
    """The public schema is backend-only: RLS is on and JWT roles have no table access."""
    engine = create_async_engine(POSTGRES_TEST_URL, echo=False)
    try:
        async with engine.connect() as conn:
            roles = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_roles "
                        "WHERE rolname IN ('anon', 'authenticated', 'service_role')"
                    )
                )
            ).scalar_one()
            assert roles == 3, "CI must provision the three Supabase API roles before Alembic upgrade."

            table_state = (
                await conn.execute(
                    text(
                        """
                        SELECT count(*) AS total_tables,
                               count(*) FILTER (WHERE NOT c.relrowsecurity) AS rls_disabled
                        FROM pg_class AS c
                        JOIN pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public'
                          AND c.relkind IN ('r', 'p')
                        """
                    )
                )
            ).one()
            assert table_state.total_tables > 0
            assert table_state.rls_disabled == 0

            client_table_privileges = (
                await conn.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM pg_class AS c
                        JOIN pg_namespace AS n ON n.oid = c.relnamespace
                        CROSS JOIN (
                            VALUES
                                ('anon', 'SELECT'), ('anon', 'INSERT'),
                                ('anon', 'UPDATE'), ('anon', 'DELETE'),
                                ('anon', 'TRUNCATE'), ('anon', 'REFERENCES'),
                                ('anon', 'TRIGGER'), ('anon', 'MAINTAIN'),
                                ('authenticated', 'SELECT'), ('authenticated', 'INSERT'),
                                ('authenticated', 'UPDATE'), ('authenticated', 'DELETE'),
                                ('authenticated', 'TRUNCATE'), ('authenticated', 'REFERENCES'),
                                ('authenticated', 'TRIGGER'), ('authenticated', 'MAINTAIN'),
                                ('service_role', 'SELECT'), ('service_role', 'INSERT'),
                                ('service_role', 'UPDATE'), ('service_role', 'DELETE'),
                                ('service_role', 'TRUNCATE'), ('service_role', 'REFERENCES'),
                                ('service_role', 'TRIGGER'), ('service_role', 'MAINTAIN')
                        ) AS requested(role_name, privilege_name)
                        WHERE n.nspname = 'public'
                          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                          AND has_table_privilege(
                                requested.role_name, c.oid, requested.privilege_name
                          )
                        """
                    )
                )
            ).scalar_one()
            assert client_table_privileges == 0

            callable_public_functions = (
                await conn.execute(
                    text(
                        """
                        SELECT count(*)
                        FROM pg_proc AS p
                        JOIN pg_namespace AS n ON n.oid = p.pronamespace
                        WHERE n.nspname = 'public'
                          AND p.prokind IN ('f', 'p')
                          AND (
                              has_function_privilege('anon', p.oid, 'EXECUTE')
                              OR has_function_privilege('authenticated', p.oid, 'EXECUTE')
                              OR has_function_privilege('service_role', p.oid, 'EXECUTE')
                          )
                        """
                    )
                )
            ).scalar_one()
            assert callable_public_functions == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_new_public_objects_do_not_receive_client_privileges_by_default():
    """App and Supabase dashboard owners must both create private-by-default objects."""
    engine = create_async_engine(POSTGRES_TEST_URL, echo=False)
    try:
        for creator_role in (None, "supabase_admin"):
            suffix = uuid.uuid4().hex
            table_name = f"__public_acl_probe_{suffix}"
            sequence_name = f"__public_acl_sequence_{suffix}"
            function_name = f"__public_acl_function_{suffix}"

            async with engine.connect() as conn:
                transaction = await conn.begin()
                try:
                    if creator_role:
                        await conn.execute(text("SET LOCAL ROLE supabase_admin"))

                    await conn.execute(
                        text(f'CREATE TABLE public."{table_name}" (id integer PRIMARY KEY)')
                    )
                    await conn.execute(
                        text(f'CREATE SEQUENCE public."{sequence_name}"')
                    )
                    await conn.execute(
                        text(
                            f'CREATE FUNCTION public."{function_name}"() '
                            "RETURNS integer LANGUAGE sql AS $$ SELECT 1 $$"
                        )
                    )

                    table_grants = (
                        await conn.execute(
                            text(
                                f"""
                                SELECT count(*)
                                FROM (
                                    VALUES
                                        ('anon', 'SELECT'), ('anon', 'INSERT'),
                                        ('anon', 'UPDATE'), ('anon', 'DELETE'),
                                        ('anon', 'TRUNCATE'), ('anon', 'REFERENCES'),
                                        ('anon', 'TRIGGER'), ('anon', 'MAINTAIN'),
                                        ('authenticated', 'SELECT'), ('authenticated', 'INSERT'),
                                        ('authenticated', 'UPDATE'), ('authenticated', 'DELETE'),
                                        ('authenticated', 'TRUNCATE'), ('authenticated', 'REFERENCES'),
                                        ('authenticated', 'TRIGGER'), ('authenticated', 'MAINTAIN'),
                                        ('service_role', 'SELECT'), ('service_role', 'INSERT'),
                                        ('service_role', 'UPDATE'), ('service_role', 'DELETE'),
                                        ('service_role', 'TRUNCATE'), ('service_role', 'REFERENCES'),
                                        ('service_role', 'TRIGGER'), ('service_role', 'MAINTAIN')
                                ) AS requested(role_name, privilege_name)
                                WHERE has_table_privilege(
                                    requested.role_name, 'public."{table_name}"',
                                    requested.privilege_name
                                )
                                """
                            )
                        )
                    ).scalar_one()
                    assert table_grants == 0, f"Client table grants leaked for owner {creator_role!r}"

                    sequence_grants = (
                        await conn.execute(
                            text(
                                f"""
                                SELECT count(*)
                                FROM (
                                    VALUES
                                        ('anon', 'USAGE'), ('anon', 'SELECT'), ('anon', 'UPDATE'),
                                        ('authenticated', 'USAGE'), ('authenticated', 'SELECT'), ('authenticated', 'UPDATE'),
                                        ('service_role', 'USAGE'), ('service_role', 'SELECT'), ('service_role', 'UPDATE')
                                ) AS requested(role_name, privilege_name)
                                WHERE has_sequence_privilege(
                                    requested.role_name, 'public."{sequence_name}"',
                                    requested.privilege_name
                                )
                                """
                            )
                        )
                    ).scalar_one()
                    assert sequence_grants == 0, f"Client sequence grants leaked for owner {creator_role!r}"

                    function_grants = (
                        await conn.execute(
                            text(
                                f"""
                                SELECT
                                    has_function_privilege('anon', 'public."{function_name}"()', 'EXECUTE')
                                    OR has_function_privilege('authenticated', 'public."{function_name}"()', 'EXECUTE')
                                    OR has_function_privilege('service_role', 'public."{function_name}"()', 'EXECUTE')
                                """
                            )
                        )
                    ).scalar_one()
                    assert function_grants is False, f"Client function EXECUTE leaked for owner {creator_role!r}"
                finally:
                    await transaction.rollback()
    finally:
        await engine.dispose()
