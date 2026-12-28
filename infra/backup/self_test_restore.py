"""Build-time, credential-free integration test for the isolated PostgreSQL restore path."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from backup_to_r2 import validate_archive_restore


SOURCE_PORT = "55431"


def run(command: list[str], *, env: dict[str, str] | None = None, stage: str) -> None:
    result = subprocess.run(
        command,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=180,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{stage} failed with exit code {result.returncode}.")


def main() -> None:
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="vaisentra-backup-selftest-") as temp:
        work_dir = Path(temp)
        data_dir = work_dir / "source-pgdata"
        log_path = work_dir / "source-postgres.log"
        archive_path = work_dir / "source-public.dump"

        run(
            [
                "initdb", "-D", str(data_dir), "--username=postgres",
                "--auth-local=trust", "--auth-host=trust", "--no-sync",
            ],
            stage="self-test source initdb",
        )
        run(
            [
                "pg_ctl", "-D", str(data_dir), "-l", str(log_path),
                "-o", f"-h 127.0.0.1 -p {SOURCE_PORT} -c fsync=off -c synchronous_commit=off",
                "-w", "start",
            ],
            stage="self-test source PostgreSQL startup",
        )
        env = os.environ.copy()
        env["PGHOST"] = "127.0.0.1"
        env["PGPORT"] = SOURCE_PORT
        env["PGUSER"] = "postgres"
        try:
            schema_sql = """
            CREATE ROLE authenticated NOLOGIN;
            CREATE SCHEMA auth;
            CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS 'SELECT NULL::uuid';
            CREATE TABLE public.users (id text PRIMARY KEY);
            CREATE TABLE public.rides (id text PRIMARY KEY);
            ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
            CREATE POLICY users_authenticated_read
              ON public.users FOR SELECT TO authenticated
              USING (auth.uid() IS NULL);
            INSERT INTO public.users (id) VALUES ('self-test-user');
            INSERT INTO public.rides (id) VALUES ('self-test-ride');
            """
            run(
                ["psql", "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c", schema_sql],
                env=env,
                stage="self-test source schema creation",
            )
            run(
                [
                    "pg_dump", "--no-password", "--format=custom", "--no-owner",
                    "--no-acl", "--schema=public", "--file", str(archive_path),
                    "--dbname", "postgres",
                ],
                env=env,
                stage="self-test source pg_dump",
            )
            result = validate_archive_restore(archive_path, work_dir)
            if result.get("verified_core_tables") != ["users", "rides"]:
                raise RuntimeError("Self-test restore did not verify both core tables.")
            if result.get("verified_rls_policies") != 1:
                raise RuntimeError("Self-test restore did not recreate the RLS policy.")
            print(json.dumps({
                "status": "passed",
                "restored_public_tables": result["restored_public_tables"],
                "verified_core_tables": result["verified_core_tables"],
                "verified_rls_policies": result["verified_rls_policies"],
            }, sort_keys=True))
        finally:
            subprocess.run(
                ["pg_ctl", "-D", str(data_dir), "-m", "immediate", "-w", "stop"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=False,
            )


if __name__ == "__main__":
    main()
