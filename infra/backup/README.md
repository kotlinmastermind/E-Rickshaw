# Vaisentra encrypted PostgreSQL backups

This worker is intentionally separate from the rider/driver API service. It uses
the PostgreSQL 18 client and a throwaway PostgreSQL 18 cluster to prove that the
application schema can be restored before a backup is marked verified.

## Backup scope

- Dumps the PostgreSQL `public` application schema using custom-format `pg_dump`.
- Encrypts the dump in a streaming AES-256-GCM envelope before upload.
- Uploads to a temporary private R2 object, downloads it again, verifies the
  ciphertext digest, decrypts it, and compares the plaintext SHA-256.
- Restores the downloaded plaintext into an isolated local PostgreSQL 18
  cluster and requires restored application tables to exist.
- Publishes the object under `vaisentra-backups/{environment}/verified/` only
  after the remote round-trip and restore check pass.
- Applies a 35-day retention policy to the verified prefix only. Staging objects
  are removed on successful verification, and stale staging objects older than
  one day are pruned on the next successful run. Failure cleanup is best-effort.

The worker does **not** dump Supabase-managed internal schemas such as `auth`,
`storage`, `realtime`, or `extensions`, nor does it back up objects in other
R2 buckets. It backs up the Vaisentra application schema in PostgreSQL. A
separate export/recovery plan is required for any Supabase-managed identity or
storage data that the deployment depends on.

## Environment variables

Each deployment must use its own values and bucket:

| Variable | QA | Production |
|---|---|---|
| `BACKUP_ENVIRONMENT` | `qa` | `production` |
| `BACKUP_DATABASE_URL` | QA direct/session-pooler PostgreSQL URL | Production direct/session-pooler PostgreSQL URL |
| `R2_ACCOUNT_ID` | Cloudflare account ID | Cloudflare account ID |
| `R2_ACCESS_KEY_ID` | QA-scoped R2 key | Production-scoped R2 key |
| `R2_SECRET_ACCESS_KEY` | QA secret | Production secret |
| `R2_BUCKET_DATABASE_BACKUPS` | `vaisentra-database-backups-qa` | `vaisentra-database-backups` |
| `BACKUP_ENCRYPTION_KEY` | unique 64-hex-character key | different unique 64-hex-character key |
| `BACKUP_ENCRYPTION_KEY_PREVIOUS` | optional comma-separated previous keys | optional comma-separated previous keys |
| `BACKUP_RETENTION_DAYS` | optional, defaults to 35 | optional, defaults to 35 |

The worker refuses QA writes to a non-`-qa` bucket and refuses Production
writes to a bucket ending in `-qa`. Use separate encryption keys for QA and
Production. Never reuse the Production database URL or backup key in QA.

`BACKUP_DATABASE_URL` must use a direct PostgreSQL endpoint or a **session-mode**
pooler endpoint suitable for `pg_dump` (not a transaction-mode pooler). Use the
dedicated `vaisentra_backup_reader` role provisioned by Alembic migration
`20261229_01`. It has `BYPASSRLS` only to read the full application dataset,
SELECT-only table/sequence privileges, no write/DDL/database-creation/role-
creation privileges, a two-connection limit, and a read-only transaction default.
PostgreSQL may grant the role creator one ADMIN OPTION membership on the new
role; the migration allows only the current database administrator as that
member, with INHERIT and SET ROLE both false. The backup role is not a member
of any other role and cannot inherit or assume any other role's privileges.
The migration deliberately creates it with **no password**. After the relevant
Production or QA Alembic migration is deployed, connect to that project's
PostgreSQL database over TLS as the database administrator using psql.
Confirm SHOW password_encryption; returns scram-sha-256 (otherwise set it for
the session), then run the interactive psql command:

```text
\password vaisentra_backup_reader
```

Choose a unique 64-character hexadecimal password. The interactive prompt
does not echo the password or put it in the SQL statement/history. Use it only
in the matching GitHub Environment's database URL secret. The Supabase session
pooler username format is normally
vaisentra_backup_reader.<project-ref>; use the exact TLS session-mode URL
shown by Supabase. Do not reuse credentials between Production and QA. Never
put the password in source control, issues, application logs or chat.

Use an R2 API token scoped only to the matching environment's database-backup
bucket with Object Read, Object Write, Object List, and Object Delete permissions.
Do not enable public access or attach a CDN domain to this private backup bucket.

The key file format records a non-secret key identifier. During key rotation,
keep the previous key in `BACKUP_ENCRYPTION_KEY_PREVIOUS` until all backups
encrypted with it have expired or have been re-encrypted and verified.

## Production GitHub Actions schedule (no paid Render Cron)

The repository is public. The Production backup workflow uses the standard
GitHub-hosted Ubuntu runner, which GitHub documents as free for public
repositories. It avoids adding a paid Render Cron service.

Workflow: .github/workflows/production-backup.yml

The workflow is scheduled hourly, but it remains intentionally **disabled**
until the owner creates the environment secrets and sets the explicit
repository variable below. A skipped schedule is not a backup and must not be
treated as successful backup coverage.

### One-time activation

1. In GitHub repository Settings → Environments, create an environment named
   production-backups.
2. Add these secrets to that environment:
   - PRODUCTION_BACKUP_DATABASE_URL — dedicated backup database role using a
     TLS-enforced direct or Supabase session-mode endpoint. Do not use port 6543.
   - PRODUCTION_BACKUP_ENCRYPTION_KEY — unique 64-hex-character Production key.
   - PRODUCTION_BACKUP_R2_ACCESS_KEY_ID — dedicated R2 token scoped only to the
     Production database-backup bucket.
   - PRODUCTION_BACKUP_R2_SECRET_ACCESS_KEY — matching R2 secret.
3. In repository Settings → Secrets and variables → Actions → Variables, add
   PRODUCTION_BACKUP_ENABLED with value true.
4. Run the workflow manually once and verify its successful JSON summary and
   the encrypted object in the private Production backup bucket.
5. Confirm a real isolated restore and retain the evidence before closing
   Production backup issue #219.

The Production workflow hard-codes the already verified Production bucket name
and Cloudflare account ID. It never reads the Render API database URL or reuses
the general-purpose application R2 key. Missing secrets fail before backup;
the activation variable prevents a schedule from silently pretending to back
up while configuration is incomplete.

GitHub standard hosted runners are free for this public repository. The worker
still needs enough temporary runner disk for the downloaded dump and a second
restored copy. If the database grows beyond the runner's available storage,
the backup must fail and the restore execution strategy must be changed rather
than publishing an unverified backup. No paid larger runner or Render resource
is created by this workflow.

The Production workflow does not configure QA backups. QA must use a separate
workflow, QA-only session-mode database URL, QA encryption key, QA R2 token and
the dedicated vaisentra-database-backups-qa bucket. Production and QA secrets
must never be reused.

## QA GitHub Actions schedule (strictly separate)

QA has its own independent workflow: .github/workflows/qa-backup.yml. It is
also scheduled hourly on the free standard GitHub-hosted runner, but remains
disabled until the QA-only environment secrets and activation variable are
created.

Create a GitHub Environment named qa-backups and add only these QA secrets:
- QA_BACKUP_DATABASE_URL — QA direct/session-mode PostgreSQL URL with TLS.
- QA_BACKUP_ENCRYPTION_KEY — separate 64-hex-character QA key.
- QA_BACKUP_R2_ACCESS_KEY_ID — R2 token scoped only to the QA database-backup bucket.
- QA_BACKUP_R2_SECRET_ACCESS_KEY — matching QA secret.

Set the repository variable QA_BACKUP_ENABLED=true only after all four secrets
are configured. The workflow hard-codes BACKUP_ENVIRONMENT=qa and
R2_BUCKET_DATABASE_BACKUPS=vaisentra-database-backups-qa. It rejects the
Production bucket by the worker's environment/bucket guard. No Production
database URL, R2 bucket token, encryption key or backup object is read or
written by the QA workflow.

## Evidence

A successful run emits a JSON summary with the environment, R2 object key,
plaintext/ciphertext SHA-256, upload round-trip state, restored public-table
count, and retention result. It never prints connection URLs, R2 credentials,
or encryption key material. A failed run exits non-zero and does not publish
the staging object as a verified backup.
