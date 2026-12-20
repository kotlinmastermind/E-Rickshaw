# Cloudflare R2 storage integration

## Current rollout state

Cloudflare R2 contains these manually provisioned Standard/APAC buckets:

| Purpose | Production bucket | Access model |
|---|---|---|
| Website/static public assets | `vaisentra-public-assets` | Public CDN hostname active; application uploads remain gated |
| Customer identity documents | `vaisentra-customer-documents` | Private |
| Driver documents | `vaisentra-driver-documents` | Private |
| Vehicle inspections and ride media | `vaisentra-ride-media` | Private |
| PostgreSQL backup exports | `vaisentra-database-backups` | Private |

The Production CDN hostname `cdn.vaisentratechnologies.in` is attached only to `vaisentra-public-assets`; Cloudflare reports both domain ownership and SSL as active. The four Production private buckets have no custom domain and their `r2.dev` access is disabled. Do not attach the Production CDN hostname to a private bucket.

Five independent QA buckets also exist: `vaisentra-public-assets-qa`, `vaisentra-customer-documents-qa`, `vaisentra-driver-documents-qa`, `vaisentra-ride-media-qa`, and `vaisentra-database-backups-qa`. No QA bucket has a custom domain, and all five have `r2.dev` access disabled. The QA CDN hostname `cdn-qa.vaisentratechnologies.in` has no DNS record or R2 custom-domain attachment yet.

The backend integration is opt-in. `OBJECT_STORAGE_BACKEND` defaults to `supabase`, so existing production and QA deployments continue using Supabase until scoped R2 credentials, QA deployment, and the independent QA object-storage smoke tests are complete.

## Backend environment

Production Render service:

- `OBJECT_STORAGE_BACKEND=supabase` (keep this value until the explicit cutover)
- `R2_ACCOUNT_ID`
- `R2_ACCESS_KEY_ID`
- `R2_SECRET_ACCESS_KEY`
- `R2_BUCKET_PUBLIC_ASSETS=vaisentra-public-assets`
- `R2_BUCKET_CUSTOMER_DOCUMENTS=vaisentra-customer-documents`
- `R2_BUCKET_DRIVER_DOCUMENTS=vaisentra-driver-documents`
- `R2_BUCKET_RIDE_MEDIA=vaisentra-ride-media`
- `R2_BUCKET_DATABASE_BACKUPS=vaisentra-database-backups`
- `R2_PUBLIC_BASE_URL=https://cdn.vaisentratechnologies.in`
- `R2_PUBLIC_ASSETS_ENABLED=false` until QA and public-avatar delivery have been verified; the Production CDN itself is already active.

When `OBJECT_STORAGE_BACKEND=r2` and `R2_PUBLIC_ASSETS_ENABLED=true`, newly uploaded profile avatars are written to the public-assets bucket with immutable one-year caching and the returned URL uses the configured CDN hostname. Existing local avatar URLs are not migrated by this change. Keep the flag false until the R2 backend is deployed and the public-assets upload and HTTPS delivery are verified in QA.

Use an R2 API token scoped only to the required buckets and required object read/write permissions. Keep its S3 Access Key ID and Secret Access Key in the Render backend environment only. Never commit them or place them in either Android application or Admin frontend.

QA must use only the separate `-qa` buckets. Do not enable public-avatar delivery in QA until `cdn-qa.vaisentratechnologies.in` has a DNS record, is attached to `vaisentra-public-assets-qa`, and has active ownership and SSL status. Never let QA write to Production buckets.

## Private object handling

The R2 provider implements the existing storage interface for driver documents, driver vehicle-inspection photos, ride audio, and support attachments. Customer KYC uses its separate fail-closed storage service. New R2 records use `r2://bucket/key` in the existing PostgreSQL storage-path columns; no schema migration is required.

Private objects are uploaded with their MIME type and `Cache-Control: private, no-store`. The API authorizes a caller before creating a short-lived signed GET URL (maximum one hour). Private KYC/driver/ride files must not be served from the public CDN hostname.

The R2-mode provider remains able to read older Supabase `private://` records and legacy local paths through the existing provider. This is read compatibility, not an automatic migration. Existing objects must be copied and verified before any old Supabase storage bucket is removed.

## Current exclusions / next rollout steps

- Production CDN (`cdn.vaisentratechnologies.in`) is verified active, but `R2_PUBLIC_ASSETS_ENABLED` remains false until QA R2 validation and a deliberate rollout. QA CDN (`cdn-qa.vaisentratechnologies.in`) is not configured. Existing local avatar URLs are not migrated by this change.
- Static website logos, banners and other public assets need their own upload/deployment path; private upload endpoints must not be repurposed for public assets.
- The database-backups bucket is provisioned but no automated PostgreSQL export job has been configured by this change. The admin GeoJSON import still stores its queued compressed payload in PostgreSQL and is not migrated to R2 in this change.
- Before switching Production to R2: create a least-privilege R2 API token, configure Render secrets, create/verify QA buckets, run upload/download/delete and authorization tests, then perform a controlled deployment.


## One-time Production connectivity smoke test

The backend contains a guarded, temporary startup smoke test for validating the Production S3 credentials through the same Boto3 client used by the application. It is disabled unless Render explicitly sets `R2_PRODUCTION_SMOKE_RUN_ON_START=true`. Before enabling it, keep `OBJECT_STORAGE_BACKEND=supabase` and `R2_PUBLIC_ASSETS_ENABLED=false`.

The test requires the exact Production Customer Documents, Driver Documents, and Ride Media buckets. It writes one unique disposable object in each bucket, reads it back through Boto3, fetches it through a short-lived presigned URL, deletes it, and verifies that it is absent. It does not list buckets, inspect real records, or touch the Public Assets or Database Backups buckets. Failures are logged without preventing the API from starting on Supabase.

Set the one-time Render flag to `true` for one deploy, verify the three `R2_PRODUCTION_SMOKE_PASS` and final `R2_PRODUCTION_SMOKE_COMPLETE` log entries, then immediately set the flag to `false` and deploy again. Do not enable the flag permanently; a future service restart would otherwise repeat the disposable writes.


The same one-time run also emits a read-only `LEGACY_LOCAL_FILE_AUDIT` summary for absolute `storage_path` records in `driver_documents` and `driver_vehicle_inspection_photos`. It reports only counts for files present under the current local storage root, files present elsewhere, and missing/unreadable files; it never logs paths or reads file contents. This audit does not rewrite database references or migrate files.
