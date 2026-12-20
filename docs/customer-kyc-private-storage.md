# Customer KYC private storage setup

The Customer KYC API stores document metadata in PostgreSQL and document bytes only in a dedicated private object-storage bucket. It intentionally does not use the legacy driver-document local-filesystem fallback. Supabase Storage remains the default backend; Cloudflare R2 is an opt-in backend selected with `OBJECT_STORAGE_BACKEND=r2`.

## Supabase Storage setup (default backend)

1. In Supabase Dashboard, open **Storage** and create a bucket named `customer-kyc-documents`.
2. Set the bucket to **Private** (public access disabled).
3. Set the bucket file-size limit to **5 MB**.
4. Allow only these MIME types: `application/pdf`, `image/jpeg`, and `image/png`.
5. Do not add public read policies. The backend uses its server-side service-role credential after checking that the bucket is private.

## Cloudflare R2 setup (explicit opt-in)

1. Create a dedicated private bucket named `vaisentra-customer-documents` in Production. Do not attach a custom domain or enable public access for this bucket.
2. Keep customer documents separate from `vaisentra-public-assets`.
3. For QA, use a separate bucket such as `vaisentra-customer-documents-qa`; never point QA at the Production bucket.
4. Configure the R2 S3 credentials only in the backend deployment environment. Never put them in Android, Admin JavaScript, Git, or client-visible environment variables.
5. Set `OBJECT_STORAGE_BACKEND=r2` only after the QA environment has its own R2 buckets and an upload / signed-download / delete test has passed.

R2 environment variables:

- `OBJECT_STORAGE_BACKEND=r2`
- `R2_ACCOUNT_ID`
- `R2_ACCESS_KEY_ID`
- `R2_SECRET_ACCESS_KEY`
- `R2_BUCKET_CUSTOMER_DOCUMENTS` (Production: `vaisentra-customer-documents`; QA: its separate `-qa` bucket)

R2 private-object references use the `r2://bucket/key` scheme in the existing PostgreSQL `storage_path` column. No schema migration is needed. Signed downloads are short-lived and issued only after the existing API authorization checks.

## Required backend environment (Supabase mode)

Configure these variables in the backend deployment environment (for Render, add them under the web service's Environment settings):

- `SUPABASE_URL`: existing Supabase project URL.
- `SUPABASE_SERVICE_ROLE_KEY`: Supabase service-role secret. Keep it server-side only; never place it in either Android app, Admin JavaScript, a public environment variable, or Git.
- `CUSTOMER_KYC_STORAGE_BUCKET`: `customer-kyc-documents` (already declared in `render.yaml`).

The existing generic `SUPABASE_KEY` is deliberately not reused for customer identity documents. The dedicated service-role variable avoids accidentally using a publishable/anon key.

## Runtime safeguards

- In Supabase mode, upload, signed-download, and delete operations verify that the configured bucket exists and reports `public=false`.
- In R2 mode, customer documents use only the dedicated `R2_BUCKET_CUSTOMER_DOCUMENTS`; the backend rejects configuration that aliases the public-assets bucket. R2 objects are written with `Cache-Control: private, no-store`.
- Missing credentials, an inaccessible bucket, or a storage outage fail closed with HTTP 503. There is no local-disk fallback.
- Admin document links are short-lived (60 seconds) and issued only after Admin authentication; issuance is audited.
- The current manual-review allowlist is PAN Card, Driving Licence, Passport, and Voter ID. Aadhaar is not accepted by this customer upload flow.
- Document approval is a manual document-review outcome only. It does not set `users.is_verified` or claim government-source verification.
- Do not enable customer document submission in production until the selected storage backend, its dedicated private bucket, and its backend-only credentials have been configured and verified.
- This first release performs manual document review only; it does not run OCR, government-source verification, or antivirus/malware scanning. Add malware scanning and approve a formal retention schedule before treating the workflow as production-complete.
