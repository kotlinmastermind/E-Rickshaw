# Vaisentra Security Operations

This document records layered controls for the Customer Android app, Driver Android app,
Admin SPA, FastAPI backend, PostgreSQL/Supabase, Redis, Cloudflare and Render.

## Applied controls

- Cloudflare zone vaisentratechnologies.in is configured for Full (Strict) TLS.
- Cloudflare Always Use HTTPS is enabled. The production apex, www and api DNS records
  are proxied through Cloudflare. The zone minimum TLS version is 1.2, TLS 1.3 is
  enabled, and the SSL mode is Full (Strict).
- The zone-level http_request_firewall_managed entry point now executes the
  Cloudflare Managed Free Ruleset on incoming requests. This is the Free-plan managed
  ruleset, not the full paid Cloudflare Managed Ruleset or an on-premises network IPS.
- A request-header transform rule injects a high-entropy origin-authentication
  header for the proxied production apex, www and api hostnames. Production Render
  configuration contains the matching secret and enforcement flag. Application logs
  from 2026-12-28 show direct/untrusted-origin GET and HEAD requests being rejected
  with HTTP 403, confirming that the HTTP origin guard is active; /health/live remains
  exempt for platform health checks. The edge header value is never placed in source
  control or ordinary application logs. WebSocket origin-guard behavior still requires
  a controlled live handshake test.
- A custom Cloudflare firewall rule blocks secret/configuration/VCS paths,
  private-key and database-backup file extensions, and common exploit/scanner paths
  before they reach the origin. The live expression covers .env/.git/.svn/.hg/.bzr,
  .aws/.ssh/.docker/.npmrc/.pypirc, .htaccess/.htpasswd/.DS_Store/.idea/.vscode,
  phpMyAdmin, WordPress login/admin, xmlrpc, PHPUnit, actuator/env, server-status,
  config.php, .pem/.key/.p12/.pfx/.jks/.keystore and .bak/.old/.orig/.sql.
  The updated expression was read back from the live Cloudflare custom-firewall
  entrypoint. No intentional probe burst was sent to Production.
- Backend client-IP resolution trusts Cloudflare CF-Connecting-IP only when the direct
  peer is inside Cloudflare's published IPv4/IPv6 proxy ranges, or when the per-request
  origin-authentication secret has already verified that Cloudflare injected the request.
  A custom TRUSTED_PROXY_IPS list overrides the ranges; wildcard trust is rejected.
  This permits accurate IP-scoped Redis limits behind Render's ingress without allowing
  direct-origin callers to spoof forwarded-client-IP headers.
- The existing Cloudflare-managed L7 DDoS ruleset is present on the zone.
- Cloudflare edge HSTS is enabled for one year with includeSubDomains enabled,
  preload disabled, and X-Content-Type-Options nosniff enabled. All DNS records
  currently present in the zone are proxied through Cloudflare. FastAPI also emits
  HSTS in production/staging, disables caching for authentication, admin, payment,
  KYC and document responses, and records structured security events for 401, 403
  and 429.
- The deployed application code includes JWT-backed active-session checks and
  revocation, role/permission enforcement, TOTP administrator MFA enrollment, Redis
  rate limiting, sensitive-field encryption helpers, PII redaction, private R2 document
  storage and RLS migration checks. Live end-to-end verification is still required for
  every sensitive workflow; code presence alone is not proof of each control's operation.
- GitHub Actions blocks on Python Bandit SAST, pip-audit, CodeQL and Gitleaks scans of
  newly introduced commits. A separate scheduled/manual Gitleaks job inventories the
  full history. GitHub Dependency Review is unavailable until the repository Dependency
  Graph is enabled; Dependabot checks Python, Gradle and Actions dependencies weekly.
- The scheduled/manual OWASP ZAP Baseline workflow is available for the Production
  API. It is passive and report-only; the 2026-12-29 baseline completed with zero FAIL
  findings. It does not perform active attacks and does not replace an authorized
  penetration test.

- The first Production OWASP ZAP Baseline scan (2026-12-29) completed with 57
  baseline checks passing, 11 warning categories, and zero FAIL findings. The report
  flagged the unknown /sitemap.xml path because the SPA catch-all served index.html
  for that .xml path; this is a routing false positive, now fixed by treating .xml as a
  static-asset extension so missing XML files return 404 rather than Admin HTML.
- Third-party browser assets in the Admin SPA and Swagger UI are pinned to immutable
  versions and protected with SHA-384 Subresource Integrity. Swagger UI is served with
  a per-response nonce CSP and no-store caching. Admin HTML continues to use its
  dedicated CSP; the API docs are not excluded from security headers.
- Production responses now carry Permissions-Policy, COOP and CORP. COEP remains
  deliberately unset: enabling require-corp/credentialless globally without a complete
  audit of Mapbox workers, fonts, and payment popups could break legitimate cross-origin
  resources; revisit only with a tested cross-origin-isolation requirement.

## Cloudflare authentication edge rate limiting (Production active)

On 2026-12-30, the Production zone's single Free-plan http_ratelimit entrypoint
rule was expanded and read back from the live ruleset. It matches exactly these
24 authentication paths (session-revocation endpoints are deliberately excluded):

- OTP and password recovery: /api/v1/auth/otp/request, /api/v1/auth/otp/send,
  /api/v1/auth/otp/verify, /api/v1/auth/password/reset-with-otp,
  /api/v1/auth/recovery/request, /api/v1/auth/recovery/reset-password.
- Password, account and session lifecycle: /api/v1/auth/password/login,
  /api/v1/auth/password/register, /api/v1/auth/login,
  /api/v1/auth/login/unified, /api/v1/auth/signup/customer,
  /api/v1/auth/signup/driver, /api/v1/auth/oauth/apple,
  /api/v1/auth/change-password, /api/v1/auth/token/refresh,
- Admin authentication: /api/v1/auth/admin/password/login,
  /api/v1/auth/admin/mfa/setup, /api/v1/auth/admin/mfa/enable,
  /api/v1/auth/admin/invitations/accept, /api/v1/auth/mfa/challenge-verify.
- Passkey and email verification: /api/v1/auth/passkey/login-challenge,
  /api/v1/auth/passkey/login-verify, /api/v1/auth/email/send-verification,
  /api/v1/auth/email/verify.

The rule counts by source IP and Cloudflare colocation (cf.colo.id + ip.src),
then blocks bursts above 20 matching requests in a 10-second period for 10 seconds.
Ride booking, driver GPS/location, map, chat, payment and non-listed Admin routes
are not matched by this rule.

This uses the one rate-limit rule available on the current Cloudflare Free zone.
It is edge mitigation, not an account-wide identity-aware limiter. Several mobile
users may share a carrier NAT IP/colocation and can contribute to the same aggregate
counter. Watch for false positives and adjust only after reviewing production
traffic. The live rule was verified by read-back; an intentional burst test was not
sent because it could block real users sharing the caller's public IP.

## Application-layer IDS / IPS (Production deployed; controlled blocking test pending)

A Redis-backed application-layer intrusion detector and temporary blocking control
was merged in PR #224 and deployed to the Production Render service on
2026-12-29 (commit e743b0d5043b4ead29b89bbf8973684128ea3046).
Production has SECURITY_IDS_ENABLED=true. Render reported the service live,
application startup complete, and /health/live HTTP 200. The initial post-deploy
observation window contained no SECURITY_IDS_UNAVAILABLE or application error
logs. These checks establish deployment and startup, but not a malicious-traffic
blocking test or a direct /health/ready Redis probe: the external readiness probe
was stopped at Cloudflare before reaching the origin. Do not claim those tests
were performed.

- Detection inputs are deliberately narrow: repeated HTTP 401 responses under
  /api/v1/auth, repeated HTTP 403 responses under Admin/KYC/Driver document
  endpoints, and repeated 404 probes for secret/VCS/private-key/known-exploit paths.
  Ordinary 403/404 responses and 429 rate-limit responses are not counted.
- Default detection window is 5 minutes. Default thresholds are 30 authentication
  failures, 20 sensitive-endpoint authorization denials, or 8 sensitive-path probes
  from one public client IP.
- A threshold creates a 15-minute automatic IP block. The IP is keyed with HMAC
  using the application SECRET_KEY; plaintext IPs are not used in Redis key names.
- Block and counter state use Redis-only strict operations, never process-local cache
  fallback. /health/live is exempt so platform health checks cannot be locked out.
- When Redis is unavailable, detection/blocking fails open for service availability
  and emits a throttled SECURITY_IDS_UNAVAILABLE warning. This is a degraded mode,
  not evidence of continuous intrusion prevention; Redis availability and alerting
  must be monitored.
- The control is application-layer heuristic detection, not a network IDS sensor,
  packet inspection engine, endpoint EDR, or SIEM. Cloudflare WAF remains the edge
  prevention layer. Centralized retention, correlation, alert routing and human
  incident acknowledgement still require a configured log destination/SIEM.

Tune thresholds only after observing real login/admin traffic. Repeated failures from
mobile-carrier NAT can represent several legitimate users sharing one public IP; keep
the automatic block temporary and review false positives before lowering thresholds.

## Authentication rate limiting (Redis fail-closed)

Authentication and OTP rate-limit scopes (`auth`, `otp_request`, and per-phone OTP
request/verify/reset counters) use the Redis-only `incr_strict` operation. They never
fall back to per-process in-memory counters, which would allow limits to diverge
between API instances. When Redis is unavailable, these endpoints return HTTP 503
with `Retry-After: 5` and `Cache-Control: no-store`; OTP/SMS dispatch and password
reset processing do not continue without a distributed counter.

Logout and logout-all use a separate bounded session-revocation limiter with the
availability-oriented fallback. Session revocation must remain reachable during a
Redis outage: the service first commits `Session.is_revoked=true` in PostgreSQL, and
the active-session dependency independently checks that database flag. The Redis
revocation marker accelerates cross-instance checks but is not the authoritative
persistence record. Do not attach the fail-closed authentication limiter to logout.

Other non-authentication scopes such as ride booking, driver accept, payment and
chat retain their existing availability-oriented fallback. Do not disable Redis
health checks to bypass an authentication 503. Restore Redis connectivity and retry.

## Android release network policy (main branch enforced by CI)

Customer and Driver main/release manifests explicitly set
android:usesCleartextTraffic="false" and android:allowBackup="false".
The only cleartext override is in each src/debug/AndroidManifest.xml for local
debugging. CI asserts this separation so a debug HTTP exception cannot silently
enter a production APK. Do not add cleartext exceptions to main, staging, or release
manifests.

## Security event schema

The backend writes one-line JSON records prefixed with SECURITY_EVENT. Events include
event_type, severity, timestamp, response status, HTTP method, path (without query
string), client IP, user ID when already authenticated, user agent and correlation ID.

The event logger intentionally excludes request bodies, authorization headers, cookies,
OTP values, tokens and query parameters. Configure a Render log drain and Cloudflare
Logpush/Security Events export to forward these records to a separately managed SIEM.
As of the current live check, no Cloudflare account- or zone-level Logpush jobs are
configured. Central SIEM ingestion, retention, alert routing and on-call
acknowledgement are therefore still outstanding.

Recommended alerts:
- repeated authentication_failure from the same IP or account;
- repeated authorization_denied against Admin, KYC, finance or document endpoints;
- spikes in rate_limit_exceeded;
- changes to administrator roles, MFA configuration, payment credentials or backup settings;
- Cloudflare WAF blocks and DDoS mitigations.

## Endpoint and corporate-device controls

Render is a managed application platform. Do not attempt to install a desktop EDR agent
inside its managed runtime. Install and centrally manage EDR on every company-owned
developer, administrator and finance workstation (for example Microsoft Defender for
Endpoint), enable disk encryption (BitLocker on Windows), automatic OS/browser updates,
screen lock and least-privilege local accounts. Revoke devices and sessions when staff
leave or a device is lost.

## Live Render configuration findings (2026-12-29)

- The GitHub API currently reports the main branch as unprotected, with no required
  status checks enforced. CI and security workflows run on pull requests, but GitHub
  branch protection is not currently gating merges. Enable a main-branch ruleset with
  required CI, CodeQL, Bandit/pip-audit and secret-scan checks in repository settings.


- The QA and Production Render web services both expose an inbound allowlist of
  0.0.0.0/0. Production Render IP allowlisting has not been changed. Production
  application-level edge-origin authentication is active: Render application logs on
  2026-12-28 show untrusted-origin GET/HEAD requests to / returning HTTP 403 and
  structured SECURITY_EVENT records. This is runtime evidence of the origin guard,
  not an independent external curl test. Render web-service IP allowlisting requires
  a Scale or Enterprise workspace plan. QA remains separately reachable at its
  Render hostname and has not been changed by this Production rollout.
- The Cloudflare DNS snapshot showed api.vaisentratechnologies.in, the apex and www
  pointing at e-rickshaw-z32z.onrender.com. Render identifies that URL as the main-branch
  E-Rickshaw service; the separate QA service is e-rickshaw-qa-api-5gdv.onrender.com.
  Do not change the CNAME or disable the Render subdomain until the custom-domain
  attachment and production traffic target have been verified.
- Render environment-variable name inspection (values were not read) found
  DATA_ENCRYPTION_KEY present on the main E-Rickshaw service but absent on the QA
  service. Do not create/rotate the QA key blindly: existing QA ciphertext may be using
  the previous SECRET_KEY-derived fallback. Migrate/re-encrypt QA data before switching.

## Required production configuration checks

1. Confirm the production DATA_ENCRYPTION_KEY is at least 32 strong, non-placeholder
   characters. Provision a different dedicated key for QA only after a migration plan.
   Preserve existing keys during rotation; re-encrypt data before retiring an old key.
   The current helper falls back to SECRET_KEY when the dedicated key is absent, so
   verify the configured key before declaring field encryption production-ready.
2. The current Cloudflare R2 configuration reports the Production customer-document,
   driver-document, ride-media and database-backup buckets have no custom domains and
   their managed r2.dev endpoints are disabled. The public-assets bucket alone has the
   active cdn.vaisentratechnologies.in custom domain. This confirms the private buckets
   are not published through R2 public domains; still complete an authenticated
   object-level signed-URL positive/negative test for KYC and driver documents before
   declaring document access fully verified. Never enable public access on those buckets.
3. Keep QA and Production database, Redis, R2 buckets, API credentials and encryption keys
   separate. Do not copy production records into QA.
4. PR #210 added a separate PostgreSQL 18 backup worker that streams AES-256-GCM
   encrypted application-schema dumps to the private environment-specific R2 bucket,
   downloads and verifies the object, decrypts it, and performs an isolated PostgreSQL
   restore before publishing it under the verified prefix. CI has passed the local
   PostgreSQL 18 dump/restore self-test, but no real Production R2 backup or restore drill
   has yet run. Production scheduling and its dedicated database URL, encryption key and
   bucket-scoped R2 credentials remain pending. Do not claim DR readiness until a real
   Production upload/download/decrypt/restore succeeds and RPO/RTO are recorded.
5. Cloudflare injects the Production origin-authentication header and the API application
   requires it for normal HTTP/WebSocket traffic; health checks remain exempt. The
   Production Render web service is still on the Free plan with inbound allowlist
   0.0.0.0/0. Render IP allowlists for web services require a Scale or Enterprise
   workspace plan, so network-level origin allowlisting is not currently applied.
   Do not upgrade the workspace or alter DNS without a separate cost/traffic plan.
6. Verify the live DNS target for api.vaisentratechnologies.in before production release.
   A DNS snapshot on 2026-12-28 showed it pointed to e-rickshaw-z32z.onrender.com;
   DNS was deliberately not changed during this security rollout.
7. A read-only Production database security snapshot on 2026-12-29 found 202 public
   tables; all 202 have RLS enabled, and anon/authenticated have no table-level SELECT
   or write grants on those tables. One public-schema function exists and neither anon
   nor authenticated can execute it. Supabase reports no critical or warning security
   issues. Its informational RLS-enabled/no-policy check is expected default-deny in
   this configuration; do not add broad policies merely to silence the lint result.

## Incident response checklist

1. Declare the incident, record the UTC start time and assign an incident commander.
2. Preserve Cloudflare, Render, Supabase, Redis and application logs; do not erase evidence.
3. Contain the affected identity/IP/session. Revoke active sessions and rotate affected
   credentials through their owning provider. Do not rotate encryption keys without a
   data re-encryption plan.
4. Disable compromised admin accounts and tokens; review role grants, MFA changes,
   payout/payment changes, document downloads and database access.
5. Restore service only after the entry point is contained and integrity is checked.
6. Restore database/media from verified off-host backups; validate row counts, migrations,
   balances, ride/payment reconciliation and access policies before reopening traffic.
7. Record scope, root cause, customer impact, evidence, recovery timestamps and corrective
   actions. Notify affected parties/regulators where applicable.

## Release acceptance checklist

- [ ] Cloudflare WAF managed rules and HTTPS redirect verified with normal API, Admin,
      Customer, Driver, R2 CDN and map-tile traffic.
- [ ] Render origin cannot bypass the intended edge policy; current 0.0.0.0/0 allowlists
      must be replaced only after confirming the exact custom-domain and health-check path.
- [ ] Production/QA DATA_ENCRYPTION_KEY values are independently configured, with QA
      encrypted fields migrated before switching from its existing fallback key.
- [ ] Admin MFA enforced and all Admin permissions tested as positive and negative cases.
- [ ] Security events visible in centralized SIEM with redaction confirmed; Logpush
      currently has no configured account- or zone-level jobs and the current Cloudflare
      connection lacks Logs Write permission.
- [ ] Application IDS/IPS is merged, enabled and deployed to Production; the deployment
      starts successfully and platform liveness returns 200. A controlled blocking test,
      direct readiness/Redis proof, alert delivery and mobile-carrier NAT false-positive
      review remain pending. Do not label network IDS/EDR/SIEM coverage as implemented.
- [ ] EDR and full-disk encryption installed on corporate endpoints.
- [ ] Bandit, pip-audit, CodeQL, Gitleaks and dependency review are passing.
- [ ] Production OWASP ZAP passive baseline workflow merged, executed, and findings
      triaged; an active penetration test remains a separately authorized exercise.
- [ ] Production and QA have separate passwordless, SELECT-only backup-reader roles;
      Production Alembic migration 20261229_01 is deployed and QA role grants were
      verified independently. No GitHub Environment DB URL/encryption/R2 secrets or
      activation variables are configured, no encrypted backup object exists, and no
      isolated Production restore drill has been completed.
- [ ] Incident response owner, escalation contacts and recovery operators assigned.

## Git secret-scan scope and historical triage

- Pull requests and pushes run blocking Gitleaks scans only over commits introduced by that change (`base..HEAD` for PRs). This prevents unrelated historical findings from masking a newly introduced credential.
- A separate scheduled/manual job scans the complete repository history and uploads a redacted inventory. Historical matches are not silently allowlisted or removed from the report.
- The first full-history inventory on 2026-12-28 reported 52 candidate findings across commits dated 2026-10-26 through 2026-12-03: 10 matched the GCP API-key detector and 42 matched the generic API-key detector. None originated in the layered-hardening PR commits. Gitleaks redacted every Secret field in the artifact.
- These are candidates, not yet confirmed active credentials. An owner must validate each candidate in its provider console without copying values into chat, issues, or logs. Revoke/rotate confirmed live backend, payment, Mapbox secret, or service-account credentials; restrict Google/Firebase client keys by API and Android package/SHA, and restrict Mapbox public tokens by scope/origin. Test fixtures and intentionally public client identifiers should be documented as reviewed findings, not used to dismiss unrelated keys.
- Do not add a broad Gitleaks allowlist or baseline until each finding is classified and any exposed active credential has been rotated. Gitleaks reports are temporary (7–30 day artifact retention); never upload unredacted reports.
## Security control boundaries and remaining external prerequisites

- The Production OTP edge rule and application IDS/IPS are active, but no intentional
  Production brute-force/burst test has been run because source-IP blocking can
  affect multiple legitimate riders behind a shared mobile-carrier NAT.
- The Driver private-document viewer has CI evidence; installation and verification
  on the physical OPPO pilot device remain outstanding.
- Production and QA each have a separate passwordless `vaisentra_backup_reader` role.
  Production Alembic migration 20261229_01 is deployed; the QA role was provisioned and
  its 168-table SELECT-only grants/default privileges were verified. The roles have no
  passwords. Backup workflows remain disabled until separate environment-specific
  GitHub Environment DB URL, AES-256 key, bucket-scoped R2 credentials and explicit
  PRODUCTION_BACKUP_ENABLED / QA_BACKUP_ENABLED variables are configured. No off-host
  encrypted backup object or isolated restore evidence exists yet.
- The current GitHub integration cannot write repository rulesets/branch protection,
  so main still has no required-check enforcement.
- Cloudflare Logpush/SIEM is not configured; the current Cloudflare token lacks the
  required Logs Write capability. Application security events remain in Render logs.
- Thirty-two legacy driver document/inspection-photo objects remain unavailable;
  recover originals only, never synthesize verification evidence.
- Mapbox token scope/pinning and vendor certificate-rotation proof remain open.

