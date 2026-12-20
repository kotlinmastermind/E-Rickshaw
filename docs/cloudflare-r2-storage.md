# Cloudflare R2 storage integration

## Current rollout state

Cloudflare R2 contains these manually provisioned Standard/APAC buckets:

| Purpose | Production bucket | Access model |
|---|---|---|
| Website/static public assets | `vaisentra-public-assets` | Public only after CDN hostname/TLS is active |
| Customer identity documents | `vaisentra-customer-documents` | Private |
| Driver documents | `vaisentra-driver-documents` | Private |
| Vehicle inspections and ride media | `vaisentra-ride-media` | Private |
| PostgreSQL backup exports | `vaisentra-database-backups` | Private |

The public CDN hostname is attached to the public-assets bucket only; Cloudflare currently reports ownership and SSL verification as pending. Do not treat the CDN as live or attach that hostname to any private bucket.

The backend integration is opt-in. `OBJECT_STORAGE_BACKEND` defaults to `supabase`, so existing production and QA deployments continue using the existing Supabase storage configuration until R2 credentials and the independent QA bucket set are configured and verified.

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
- `R2_PUBLIC_ASSETS_ENABLED=false` until the CDN custom domain's ownership and SSL status are active.

When `OBJECT_STORAGE_BACKEND=r2` and `R2_PUBLIC_ASSETS_ENABLED=true`, newly uploaded profile avatars are written to the public-assets bucket with immutable one-year caching and the returned URL uses the configured CDN hostname. Existing local avatar URLs are not migrated by this change. Keep the flag false until the CDN hostname is verified over HTTPS.

Use an R2 API token scoped only to the required buckets and required object read/write permissions. Keep its S3 Access Key ID and Secret Access Key in the Render backend environment only. Never commit them or place them in either Android application or Admin frontend.

QA must use separate buckets with the `-qa` suffix and a separate CDN hostname if public test assets are required. Do not switch QA to R2 until those buckets exist. Never let QA write to Production buckets.

## Private object handling

The R2 provider implements the existing storage interface for driver documents, driver vehicle-inspection photos, ride audio, and support attachments. Customer KYC uses its separate fail-closed storage service. New R2 records use `r2://bucket/key` in the existing PostgreSQL storage-path columns; no schema migration is required.

Private objects are uploaded with their MIME type and `Cache-Control: private, no-store`. The API authorizes a caller before creating a short-lived signed GET URL (maximum one hour). Private KYC/driver/ride files must not be served from the public CDN hostname.

The R2-mode provider remains able to read older Supabase `private://` records and legacy local paths through the existing provider. This is read compatibility, not an automatic migration. Existing objects must be copied and verified before any old Supabase storage bucket is removed.

## Current exclusions / next rollout steps

- Public profile avatar uploads can use `vaisentra-public-assets` after `R2_PUBLIC_ASSETS_ENABLED=true`; the flag remains false until CDN SSL is active. Existing local avatar URLs are not migrated by this change.
- Static website logos, banners and other public assets need their own upload/deployment path; private upload endpoints must not be repurposed for public assets.
- The database-backups bucket is provisioned but no automated PostgreSQL export job has been configured by this change. The admin GeoJSON import still stores its queued compressed payload in PostgreSQL and is not migrated to R2 in this change.
- Before switching Production to R2: create a least-privilege R2 API token, configure Render secrets, create/verify QA buckets, run upload/download/delete and authorization tests, then perform a controlled deployment.
