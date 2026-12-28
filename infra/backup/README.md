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
pooler endpoint suitable for `pg_dump` (not a transaction-mode pooler). Use a dedicated backup database role with access to every required application
table, sequence, and schema object, and with permission to read rows protected by
RLS (for example, `BYPASSRLS` where supported, or the database-owner account).
A role that sees only RLS-filtered rows is not a valid full-backup identity.
Keep the password in the Render secret value only.


Use an R2 API token scoped only to the matching environment's database-backup
bucket with Object Read, Object Write, Object List, and Object Delete permissions.
Do not enable public access or attach a CDN domain to this private backup bucket.

The key file format records a non-secret key identifier. During key rotation,
keep the previous key in `BACKUP_ENCRYPTION_KEY_PREVIOUS` until all backups
encrypted with it have expired or have been re-encrypted and verified.

## Render deployment

Create a **QA-only** Docker Cron job first:

- Runtime: Docker
- Dockerfile: `infra/backup/Dockerfile`
- Branch: `security/encrypted-r2-db-backups` for initial validation, then the
  approved main branch after merge
- Region: Singapore
- Schedule: hourly (`0 * * * *`) to target an RPO of one hour
- Required variables: QA values from the table above

Do not create or enable the Production Cron job until the QA job completes a
successful upload, remote download/decrypt, and isolated restore. Use a
resource plan with enough memory and ephemeral disk for the largest expected
database dump plus a second restored copy; the restore test deliberately fails
closed when storage or memory is insufficient.

## Evidence

A successful run emits a JSON summary with the environment, R2 object key,
plaintext/ciphertext SHA-256, upload round-trip state, restored public-table
count, and retention result. It never prints connection URLs, R2 credentials,
or encryption key material. A failed run exits non-zero and does not publish
the staging object as a verified backup.
