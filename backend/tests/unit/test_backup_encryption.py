from __future__ import annotations

import os

import pytest

from infra.backup.encryption import (
    decrypt_file,
    encrypt_file,
    load_backup_keys,
    parse_backup_key,
)


def test_backup_key_requires_256_bit_hex():
    with pytest.raises(ValueError):
        parse_backup_key("short")
    with pytest.raises(ValueError):
        parse_backup_key("z" * 64)
    assert len(parse_backup_key("ab" * 32)) == 32


def test_backup_round_trip_streams_and_records_integrity(tmp_path):
    source = tmp_path / "database.dump"
    encrypted = tmp_path / "database.dump.vsbak"
    restored = tmp_path / "database.restored.dump"
    payload = os.urandom(3 * 1024 * 1024 + 123)
    source.write_bytes(payload)
    key = parse_backup_key("01" * 32)

    encrypted_meta = encrypt_file(source, encrypted, key)
    restored_meta = decrypt_file(encrypted, restored, [key])

    assert restored.read_bytes() == payload
    assert encrypted.stat().st_mode & 0o777 == 0o600
    assert restored.stat().st_mode & 0o777 == 0o600
    assert encrypted_meta["plaintext_sha256"] == restored_meta["plaintext_sha256"]
    assert encrypted_meta["ciphertext_sha256"] == restored_meta["ciphertext_sha256"]
    assert encrypted_meta["plaintext_size_bytes"] == len(payload)
    assert encrypted_meta["ciphertext_size_bytes"] > len(payload)


def test_previous_key_can_decrypt_archives_after_key_rotation(tmp_path):
    source = tmp_path / "source.dump"
    encrypted = tmp_path / "source.vsbak"
    restored = tmp_path / "restored.dump"
    source.write_bytes(b"postgresql custom archive")
    old_key = parse_backup_key("02" * 32)
    new_key = parse_backup_key("03" * 32)

    encrypt_file(source, encrypted, old_key)
    keys = load_backup_keys("03" * 32, "02" * 32)
    decrypt_file(encrypted, restored, keys)

    assert restored.read_bytes() == source.read_bytes()
    assert keys == [new_key, old_key]


def test_backup_authentication_detects_tampering(tmp_path):
    source = tmp_path / "source.dump"
    encrypted = tmp_path / "source.vsbak"
    restored = tmp_path / "restored.dump"
    source.write_bytes(b"do not modify backup contents")
    key = parse_backup_key("04" * 32)
    encrypt_file(source, encrypted, key)

    tampered = bytearray(encrypted.read_bytes())
    tampered[-20] ^= 0x01
    encrypted.write_bytes(tampered)

    with pytest.raises(Exception):
        decrypt_file(encrypted, restored, [key])
    assert not restored.exists()


def test_key_rotation_list_rejects_duplicates_and_accepts_previous():
    keys = load_backup_keys("05" * 32, "05" * 32 + "," + "06" * 32)
    assert len(keys) == 2


def test_backup_target_environment_isolated_from_other_environment():
    from infra.backup.backup_to_r2 import validate_backup_target

    validate_backup_target("qa", "vaisentra-database-backups-qa")
    validate_backup_target("production", "vaisentra-database-backups")

    with pytest.raises(ValueError, match="dedicated database-backup bucket"):
        validate_backup_target("qa", "vaisentra-database-backups")
    with pytest.raises(ValueError, match="dedicated database-backup bucket"):
        validate_backup_target("qa", "other-database-backups-qa")
    with pytest.raises(ValueError, match="dedicated database-backup bucket"):
        validate_backup_target("production", "vaisentra-database-backups-qa")
    with pytest.raises(ValueError, match="dedicated database-backup bucket"):
        validate_backup_target("production", "vaisentra-public-assets")
    with pytest.raises(ValueError, match="BACKUP_ENVIRONMENT"):
        validate_backup_target("development", "vaisentra-database-backups-dev")


def test_database_url_password_stays_out_of_command_arguments():
    from infra.backup.backup_to_r2 import parse_database_connection

    command, env = parse_database_connection(
        "postgresql+psycopg2://vaisentra_backup_reader:p%40ss%3Aword@db.example:5432/erickshaw?sslmode=verify-full"
    )

    assert "p@ss:word" not in " ".join(command)
    assert env["PGPASSWORD"] == "p@ss:word"
    assert env["PGSSLMODE"] == "verify-full"
    assert command[command.index("--host") + 1] == "db.example"
    assert command[command.index("--port") + 1] == "5432"
    assert command[command.index("--dbname") + 1] == "erickshaw"



def test_database_subprocess_environment_excludes_backup_credentials(monkeypatch):
    from infra.backup.backup_to_r2 import parse_database_connection

    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", "a" * 64)
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "test-r2-secret")
    _, env = parse_database_connection(
        "postgresql://vaisentra_backup_reader:password@db.example:5432/erickshaw?sslmode=require"
    )

    assert env["PGPASSWORD"] == "password"
    assert "BACKUP_ENCRYPTION_KEY" not in env
    assert "R2_SECRET_ACCESS_KEY" not in env


def test_database_url_rejects_non_postgresql_scheme():
    from infra.backup.backup_to_r2 import parse_database_connection

    with pytest.raises(ValueError):
        parse_database_connection("sqlite:///not-a-postgres-database.db")


def test_database_url_rejects_disabled_tls():
    from infra.backup.backup_to_r2 import parse_database_connection

    with pytest.raises(ValueError, match="must enforce TLS"):
        parse_database_connection(
            "postgresql://vaisentra_backup_reader:password@db.example:5432/erickshaw?sslmode=disable"
        )


def test_database_url_rejects_supabase_transaction_pooler_port():
    from infra.backup.backup_to_r2 import parse_database_connection

    with pytest.raises(ValueError, match="transaction-mode pooler"):
        parse_database_connection(
            "postgresql://vaisentra_backup_reader.projectref:password@aws-0-ap-southeast-1.pooler.supabase.com:6543/erickshaw?sslmode=require"
        )
