"""Encrypted, off-site PostgreSQL application-schema backup and restore verification.

This runs as a dedicated Render Docker Cron job, never inside the API container.
It dumps only the public application schema, restores that dump into a throwaway
local PostgreSQL cluster, then encrypts/uploads/downloads/decrypts/restores the
R2 object before publishing it under the verified/ prefix.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config

try:
    from .encryption import decrypt_file, encrypt_file, load_backup_keys, parse_backup_key
except ImportError:  # Running as the standalone Docker entrypoint.
    from encryption import decrypt_file, encrypt_file, load_backup_keys, parse_backup_key

RESTORE_PORT = "55432"
RESTORE_DATABASE = "vaisentra_backup_restore_test"
OBJECT_PREFIX = "vaisentra-backups"
CURRENT_STAGE = "initialise"


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def safe_subprocess_env() -> dict[str, str]:
    """Pass only non-secret runtime settings to PostgreSQL child processes."""
    allowed = ("PATH", "LANG", "LC_ALL", "TMPDIR")
    environment = {name: os.environ[name] for name in allowed if name in os.environ}
    environment.setdefault("PATH", os.defpath)
    return environment


def validate_backup_target(environment: str, bucket: str) -> None:
    env = environment.strip().lower()
    name = bucket.strip()
    if env not in {"qa", "production"}:
        raise ValueError("BACKUP_ENVIRONMENT must be exactly 'qa' or 'production'.")
    expected_bucket = {
        "qa": "vaisentra-database-backups-qa",
        "production": "vaisentra-database-backups",
    }[env]
    if name != expected_bucket:
        raise ValueError(
            f"{env.upper()} backups must use the dedicated database-backup bucket."
        )


def parse_database_connection(database_url: str) -> tuple[list[str], dict[str, str]]:
    """Build pg_dump parameters without exposing the database password in argv."""
    normalised = database_url.strip()
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg2://", "postgresql+psycopg://"):
        if normalised.startswith(prefix):
            normalised = "postgresql://" + normalised[len(prefix):]
            break
    parsed = urlsplit(normalised)
    if parsed.scheme not in {"postgresql", "postgres"}:
        raise ValueError("BACKUP_DATABASE_URL must be a PostgreSQL connection URL.")
    if not parsed.hostname or not parsed.username or not parsed.path.strip("/"):
        raise ValueError("BACKUP_DATABASE_URL is missing host, username, or database name.")
    backup_username = unquote(parsed.username)
    if backup_username != "vaisentra_backup_reader" and not backup_username.startswith("vaisentra_backup_reader."):
        raise ValueError("BACKUP_DATABASE_URL must authenticate as the dedicated vaisentra_backup_reader role.")
    if parsed.port == 6543:
        raise ValueError("BACKUP_DATABASE_URL must not use the Supabase transaction-mode pooler on port 6543.")

    query = parse_qs(parsed.query)
    sslmode = (query.get("sslmode") or ["require"])[0].lower()
    if sslmode not in {"require", "verify-ca", "verify-full"}:
        raise ValueError("BACKUP_DATABASE_URL must enforce TLS with sslmode=require, verify-ca, or verify-full.")
    command = [
        "pg_dump",
        "--no-password",
        "--format=custom",
        "--compress=6",
        "--no-owner",
        "--no-acl",
        "--schema=public",
        "--host", parsed.hostname,
        "--port", str(parsed.port or 5432),
        "--username", unquote(parsed.username),
        "--dbname", unquote(parsed.path.lstrip("/")),
    ]
    env = safe_subprocess_env()
    if parsed.password is not None:
        env["PGPASSWORD"] = unquote(parsed.password)
    env["PGSSLMODE"] = sslmode
    env["PGAPPNAME"] = "vaisentra-offsite-backup"
    return command, env


def run_checked(command: list[str], *, env: dict[str, str] | None = None, timeout: int = 7200, stage: str) -> None:
    process_env = safe_subprocess_env()
    if env is not None:
        process_env.update(env)
    result = subprocess.run(
        command,
        env=process_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        # Never emit stderr: libpq/pg_dump diagnostics may contain host or connection details.
        raise RuntimeError(f"{stage} failed with exit code {result.returncode}.")


def sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def prepare_restore_cluster(data_dir: Path, log_path: Path) -> None:
    run_checked(
        [
            "initdb", "-D", str(data_dir), "--username=postgres",
            "--auth-local=trust", "--auth-host=trust", "--no-sync",
        ],
        timeout=180,
        stage="isolated PostgreSQL initdb",
    )
    run_checked(
        [
            "pg_ctl", "-D", str(data_dir), "-l", str(log_path),
            "-o", f"-h 127.0.0.1 -p {RESTORE_PORT} -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=20",
            "-w", "start",
        ],
        timeout=180,
        stage="isolated PostgreSQL startup",
    )


def validate_archive_restore(archive_path: Path, work_dir: Path) -> dict[str, int]:
    """Perform a real restore into a throwaway PostgreSQL 18 cluster."""
    data_dir = work_dir / "restore-pgdata"
    log_path = work_dir / "restore-postgres.log"
    prepare_restore_cluster(data_dir, log_path)
    try:
        roles_sql = """
        DO $roles$
        BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN CREATE ROLE anon; END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN CREATE ROLE authenticated; END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN CREATE ROLE service_role; END IF;
        END
        $roles$;
        """
        local_env = safe_subprocess_env()
        local_env["PGHOST"] = "127.0.0.1"
        local_env["PGPORT"] = RESTORE_PORT
        local_env["PGUSER"] = "postgres"
        run_checked(
            ["psql", "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c", roles_sql],
            env=local_env,
            timeout=60,
            stage="restore test role setup",
        )
        run_checked(
            ["createdb", "--maintenance-db=postgres", RESTORE_DATABASE],
            env=local_env,
            timeout=60,
            stage="restore test database creation",
        )
        restore_url = f"postgresql://postgres@127.0.0.1:{RESTORE_PORT}/{RESTORE_DATABASE}"
        restore_setup_sql = """
        CREATE SCHEMA IF NOT EXISTS auth;
        CREATE OR REPLACE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS 'SELECT NULL::uuid';
        CREATE OR REPLACE FUNCTION auth.role() RETURNS text LANGUAGE sql STABLE AS 'SELECT NULL::text';
        CREATE OR REPLACE FUNCTION auth.jwt() RETURNS jsonb LANGUAGE sql STABLE AS 'SELECT ''{}''::jsonb';
        -- Prepare the target database, not the maintenance database, for archive restore.
        DROP SCHEMA IF EXISTS public CASCADE;
        CREATE SCHEMA public;
        GRANT ALL ON SCHEMA public TO postgres;
        """
        run_checked(
            ["psql", "-v", "ON_ERROR_STOP=1", "-d", restore_url, "-c", restore_setup_sql],
            env=local_env,
            timeout=60,
            stage="restore test schema setup",
        )
        run_checked(
            [
                "pg_restore", "--exit-on-error", "--clean", "--if-exists",
                "--no-owner", "--no-privileges", "--single-transaction",
                "--dbname", restore_url, str(archive_path),
            ],
            env=local_env,
            timeout=7200,
            stage="isolated pg_restore",
        )
        count_result = subprocess.run(
            [
                "psql", "-v", "ON_ERROR_STOP=1", "-At", "-d", restore_url,
                "-c",
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema='public' AND table_type='BASE TABLE'",
            ],
            env=local_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )
        if count_result.returncode != 0:
            raise RuntimeError("Isolated restore table verification failed.")
        table_count = int(count_result.stdout.strip() or "0")
        required_result = subprocess.run(
            [
                "psql", "-v", "ON_ERROR_STOP=1", "-At", "-d", restore_url,
                "-c",
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema='public' AND table_type='BASE TABLE' "
                "AND table_name IN ('users', 'rides')",
            ],
            env=local_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )
        if required_result.returncode != 0:
            raise RuntimeError("Isolated restore core-table verification failed.")
        core_table_count = int(required_result.stdout.strip() or "0")
        rls_result = subprocess.run(
            [
                "psql", "-v", "ON_ERROR_STOP=1", "-At", "-d", restore_url,
                "-c",
                "SELECT count(*) FROM pg_class AS c "
                "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                "WHERE n.nspname='public' AND c.relname IN ('users', 'rides') "
                "AND c.relkind IN ('r', 'p') AND c.relrowsecurity",
            ],
            env=local_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )
        if rls_result.returncode != 0:
            raise RuntimeError("Isolated restore RLS verification failed.")
        rls_table_count = int(rls_result.stdout.strip() or "0")
        if table_count <= 0 or core_table_count != 2 or rls_table_count != 2:
            raise RuntimeError("Isolated restore did not recreate both core tables with RLS enabled.")
        return {
            "restored_public_tables": table_count,
            "verified_core_tables": ["users", "rides"],
            "verified_rls_tables": ["users", "rides"],
        }
    finally:
        subprocess.run(
            ["pg_ctl", "-D", str(data_dir), "-m", "immediate", "-w", "stop"],
            env=safe_subprocess_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )


def build_r2_client():
    account = required_env("R2_ACCOUNT_ID")
    access = required_env("R2_ACCESS_KEY_ID")
    secret = required_env("R2_SECRET_ACCESS_KEY")
    if len(account) != 32 or any(ch not in "0123456789abcdefABCDEF" for ch in account):
        raise ValueError("R2_ACCOUNT_ID must be a 32-character hexadecimal account ID.")
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 4, "mode": "standard"},
            connect_timeout=10,
            read_timeout=120,
        ),
    )


def prune_expired_backups(client, bucket: str, prefix: str, retention_days: int) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    paginator = client.get_paginator("list_objects_v2")
    expired: list[str] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            modified = item.get("LastModified")
            key = item.get("Key", "")
            if key and modified and modified < cutoff:
                expired.append(key)
    deleted = 0
    for index in range(0, len(expired), 1000):
        chunk = expired[index:index + 1000]
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in chunk], "Quiet": True},
        )
        errors = response.get("Errors", [])
        if errors:
            raise RuntimeError("R2 backup retention cleanup failed.")
        deleted += len(chunk)
    return deleted


def main() -> None:
    global CURRENT_STAGE
    os.umask(0o077)
    environment = required_env("BACKUP_ENVIRONMENT").lower()
    bucket = required_env("R2_BUCKET_DATABASE_BACKUPS")
    validate_backup_target(environment, bucket)

    keys = load_backup_keys(
        required_env("BACKUP_ENCRYPTION_KEY"),
        os.getenv("BACKUP_ENCRYPTION_KEY_PREVIOUS", ""),
    )
    database_url = required_env("BACKUP_DATABASE_URL")
    dump_command, pg_env = parse_database_connection(database_url)

    retention_days = int(os.getenv("BACKUP_RETENTION_DAYS", "35"))
    if not 7 <= retention_days <= 365:
        raise ValueError("BACKUP_RETENTION_DAYS must be between 7 and 365.")

    created_at = datetime.now(timezone.utc)
    stamp = created_at.strftime("%Y%m%dT%H%M%SZ")
    unique = uuid.uuid4().hex
    final_prefix = f"{OBJECT_PREFIX}/{environment}/verified/"
    staging_prefix = f"{OBJECT_PREFIX}/{environment}/staging/"
    final_key = f"{final_prefix}{created_at:%Y/%m/%d}/{stamp}-{unique}.pgdump.vsbak"
    staging_key = f"{staging_prefix}{stamp}-{unique}.pgdump.vsbak"

    client = build_r2_client()
    with tempfile.TemporaryDirectory(prefix="vaisentra-backup-") as temp:
        work_dir = Path(temp)
        dump_path = work_dir / "application-public.dump"
        encrypted_path = work_dir / "application-public.dump.vsbak"
        downloaded_encrypted = work_dir / "downloaded.dump.vsbak"
        decrypted_path = work_dir / "downloaded.application-public.dump"

        CURRENT_STAGE = "PostgreSQL dump"
        run_checked(
            dump_command + ["--file", str(dump_path)],
            env=pg_env,
            timeout=7200,
            stage=CURRENT_STAGE,
        )
        plaintext_sha, plaintext_size = sha256_file(dump_path)
        if plaintext_size <= 0:
            raise RuntimeError("PostgreSQL dump produced an empty archive.")

        CURRENT_STAGE = "local encrypted restore validation"
        restore_result = validate_archive_restore(dump_path, work_dir)

        CURRENT_STAGE = "AES-256-GCM encryption"
        encryption_result = encrypt_file(dump_path, encrypted_path, keys[0])

        metadata = {
            "format": "vsbk-v1",
            "backup_environment": environment,
            "created_at": created_at.isoformat(),
            "plaintext_sha256": plaintext_sha,
            "ciphertext_sha256": encryption_result["ciphertext_sha256"],
            "restore_validation": "passed",
            "encryption_key_id": encryption_result["key_id"],
        }
        extra_args = {
            "ContentType": "application/vnd.vaisentra.database-backup",
            "CacheControl": "private, no-store",
            "Metadata": {key: str(value) for key, value in metadata.items()},
        }

        CURRENT_STAGE = "R2 staging upload"
        client.upload_file(str(encrypted_path), bucket, staging_key, ExtraArgs=extra_args)

        try:
            CURRENT_STAGE = "R2 download integrity verification"
            client.download_file(bucket, staging_key, str(downloaded_encrypted))
            downloaded_cipher_sha, downloaded_cipher_size = sha256_file(downloaded_encrypted)
            original_cipher_sha, original_cipher_size = sha256_file(encrypted_path)
            if downloaded_cipher_sha != original_cipher_sha or downloaded_cipher_size != original_cipher_size:
                raise RuntimeError("R2 encrypted object integrity verification failed.")

            CURRENT_STAGE = "R2 decrypt and isolated restore verification"
            decrypt_result = decrypt_file(downloaded_encrypted, decrypted_path, keys)
            if decrypt_result["plaintext_sha256"] != plaintext_sha:
                raise RuntimeError("R2 decrypted backup checksum does not match the source dump.")
            if decrypt_result["plaintext_size_bytes"] != plaintext_size:
                raise RuntimeError("R2 decrypted backup size does not match the source dump.")
            remote_restore_result = validate_archive_restore(decrypted_path, work_dir)

            CURRENT_STAGE = "publish verified R2 backup"
            client.copy(
                {"Bucket": bucket, "Key": staging_key},
                bucket,
                final_key,
                ExtraArgs={
                    "MetadataDirective": "REPLACE",
                    "Metadata": {**extra_args["Metadata"], "restore_validation": "passed"},
                    "ContentType": extra_args["ContentType"],
                    "CacheControl": extra_args["CacheControl"],
                },
                Config=TransferConfig(
                    multipart_threshold=64 * 1024 * 1024,
                    multipart_chunksize=64 * 1024 * 1024,
                    max_concurrency=2,
                    use_threads=True,
                ),
            )
            client.delete_object(Bucket=bucket, Key=staging_key)
        except Exception:
            try:
                client.delete_object(Bucket=bucket, Key=staging_key)
            except Exception:
                pass
            raise

        CURRENT_STAGE = "R2 retention"
        cleanup_status = "passed"
        try:
            deleted = prune_expired_backups(client, bucket, final_prefix, retention_days)
            stale_staging_deleted = prune_expired_backups(client, bucket, staging_prefix, 1)
        except Exception:
            deleted = 0
            stale_staging_deleted = 0
            cleanup_status = "warning"

        print(json.dumps({
            "status": "verified",
            "environment": environment,
            "object": f"r2://{bucket}/{final_key}",
            "created_at": created_at.isoformat(),
            "plaintext_size_bytes": plaintext_size,
            "encrypted_size_bytes": original_cipher_size,
            "plaintext_sha256": plaintext_sha,
            "ciphertext_sha256": original_cipher_sha,
            "restore_test": "passed",
            "restored_public_tables": remote_restore_result["restored_public_tables"],
            "r2_round_trip": "passed",
            "retention_cleanup": cleanup_status,
            "expired_objects_deleted": deleted,
            "stale_staging_objects_deleted": stale_staging_deleted,
            "retention_days": retention_days,
        }, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({
            "status": "failed",
            "stage": CURRENT_STAGE,
            "error_type": type(exc).__name__,
        }, sort_keys=True), file=sys.stderr)
        raise SystemExit(1)
