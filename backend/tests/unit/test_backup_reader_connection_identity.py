from __future__ import annotations

import pytest

from infra.backup.backup_to_r2 import parse_database_connection


def test_backup_connection_accepts_dedicated_direct_role():
    command, environment = parse_database_connection(
        "postgresql://vaisentra_backup_reader:secret@db.example.supabase.co:5432/postgres?sslmode=require"
    )
    assert command[command.index("--username") + 1] == "vaisentra_backup_reader"
    assert environment["PGSSLMODE"] == "require"
    assert environment["PGPASSWORD"] == "secret"


def test_backup_connection_accepts_dedicated_session_pooler_username():
    command, _ = parse_database_connection(
        "postgresql://vaisentra_backup_reader.projectref:secret@pooler.example:5432/postgres?sslmode=verify-full"
    )
    assert command[command.index("--username") + 1] == "vaisentra_backup_reader.projectref"


@pytest.mark.parametrize("username", ["postgres", "service_role", "authenticated", "anon"])
def test_backup_connection_rejects_owner_and_application_roles(username):
    with pytest.raises(ValueError, match="dedicated vaisentra_backup_reader"):
        parse_database_connection(
            f"postgresql://{username}:secret@db.example.supabase.co:5432/postgres?sslmode=require"
        )


def test_backup_connection_still_rejects_transaction_pooler():
    with pytest.raises(ValueError, match="transaction-mode pooler"):
        parse_database_connection(
            "postgresql://vaisentra_backup_reader:secret@pooler.example:6543/postgres?sslmode=require"
        )


def test_backup_connection_still_requires_tls():
    with pytest.raises(ValueError, match="must enforce TLS"):
        parse_database_connection(
            "postgresql://vaisentra_backup_reader:secret@db.example.supabase.co:5432/postgres?sslmode=disable"
        )
