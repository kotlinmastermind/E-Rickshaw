# Vaisentra QA / Staging Environment

This environment is intentionally isolated from Production.

## Required resources before first deployment

1. Create a separate Supabase project for QA. Do not reuse the Production project.
2. In the QA project, create the private Storage bucket `customer-kyc-documents-qa` and apply the same access policy/security posture as Production. Do not copy Production customer documents.
3. Create a separate Upstash Redis database. Do not reuse the Production Redis database.
4. Configure the Render Blueprint using `render.qa.yaml`. The Blueprint creates only the QA web service; Supabase and Upstash remain externally managed.
5. Enter only the QA Supabase and Upstash credentials into the QA service environment.

## Database URL requirements

- `DATABASE_URL`: QA Supabase PostgreSQL URL using the async SQLAlchemy driver (`postgresql+asyncpg://`). Staging rejects the synchronous `postgresql://` scheme for this variable.
- `DATABASE_URL_SYNC`: QA Supabase PostgreSQL URL for Alembic using `postgresql+psycopg2://` or `postgresql://`.
- Both URLs must point to the same QA database. Never paste Production connection strings here.

## Redis requirements

Use the QA Upstash Redis connection string as `REDIS_URL` (the `rediss://` connection URL). The current backend Redis client connects through `REDIS_URL`; the Upstash REST URL/token pair is not consumed by this client.

## Security and operational rules

- `ENVIRONMENT=staging` requires PostgreSQL, a dedicated Supabase project, dedicated Upstash credentials, a strong generated JWT secret, a separate payout-destination encryption key, and `CORS_ALLOWED_ORIGINS`.
- Set `CORS_ALLOWED_ORIGINS` to a comma-separated list of exact HTTPS origins for the QA web clients (for example, the exact QA admin hostname). Do not use wildcards, hosted-domain suffixes, URL paths, queries, fragments, or Production origins. Staging rejects missing or non-exact entries and does not enable the development CORS regex.
- Staging rejects Razorpay Live keys. Leave Razorpay credentials unset until separate Razorpay Test Mode credentials are intentionally configured.
- Payout execution must remain `MANUAL_TRANSFER`; no automated payout execution is permitted in QA.
- Twilio Verify credentials must be configured separately for QA before OTP testing. Do not copy Production credentials without an explicit provider-side isolation decision.
- FCM credentials should be a QA Firebase project/app where possible.
- Keep the QA service at one instance while background workers are enabled. Do not scale it horizontally until worker leader coordination is implemented and verified for staging.
- The Free-plan QA service runs `alembic upgrade head` in its start command before Uvicorn starts because Render Free web services do not support `preDeployCommand`. Keep QA at exactly one instance and do not enable overlapping/manual deploys while a migration is running. Application startup itself does not create schema objects; Alembic is the sole schema migration mechanism. Migrations must remain safe for the deployed QA application version.
- QA users, rides, files, OTP traffic, and payment records must be synthetic and must never be copied into Production.

## Android

Customer and Driver Staging flavors target `https://e-rickshaw-qa-api.onrender.com/`. Render free web services may sleep while idle, so the first QA request after inactivity can be delayed during cold start.

## Deployment gate

Do not approve or sync this Blueprint until the QA Supabase project, private storage bucket, and Upstash database have been created and their credentials are ready. Blueprint creation/planning is separate from applying infrastructure.
