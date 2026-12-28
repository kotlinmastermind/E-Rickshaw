import hmac
import os
import re
from typing import Optional, List
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VALID_ENVIRONMENTS = frozenset({"development", "test", "staging", "production"})
WEAK_SECRET_VALUES = frozenset({
    "dev-insecure-secret-key-change-in-production",
    "change-me",
    "changeme",
    "secret",
    "default",
    "placeholder",
    "your-secret-key",
    "your_secret_key",
})
PLACEHOLDER_SUBSTRINGS = (
    "placeholder",
    "change-me",
    "changeme",
    "your_",
    "your-",
    "<secret",
    "<password",
    "example.com",
)


def _contains_placeholder(value: Optional[str]) -> bool:
    if not value:
        return True
    lower = value.strip().lower()
    return any(tok in lower for tok in PLACEHOLDER_SUBSTRINGS)

class Settings(BaseSettings):
    PROJECT_NAME: str = "VAISENTRA MOBILITY"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    DEBUG: bool = os.getenv("DEBUG", "False").lower() in ("true", "1", "yes")
    # Explicit test-harness mode; never enable in production or staging.
    TESTING: bool = os.getenv("TESTING", "0").lower() in ("1", "true", "yes")

    # Database (Supabase PostgreSQL Production Pooler)
    DATABASE_URL: str = os.getenv("DATABASE_URL", "")
    DATABASE_URL_SYNC: str = os.getenv("DATABASE_URL_SYNC", "")

    # Supabase Credentials
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "")
    SUPABASE_KEY: str = os.getenv("SUPABASE_KEY", "")
    SUPABASE_SERVICE_ROLE_KEY: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    CUSTOMER_KYC_STORAGE_BUCKET: str = os.getenv("CUSTOMER_KYC_STORAGE_BUCKET", "customer-kyc-documents")
    SUPABASE_PUBLISHABLE_KEY: str = os.getenv("SUPABASE_PUBLISHABLE_KEY", "")

    # Object storage is opt-in for R2; keep Supabase as the production default
    # until R2 credentials and end-to-end QA have been configured.
    OBJECT_STORAGE_BACKEND: str = os.getenv("OBJECT_STORAGE_BACKEND", "supabase")
    R2_ACCOUNT_ID: str = os.getenv("R2_ACCOUNT_ID", "")
    R2_ACCESS_KEY_ID: str = os.getenv("R2_ACCESS_KEY_ID", "")
    R2_SECRET_ACCESS_KEY: str = os.getenv("R2_SECRET_ACCESS_KEY", "")
    R2_BUCKET_PUBLIC_ASSETS: str = os.getenv("R2_BUCKET_PUBLIC_ASSETS", "vaisentra-public-assets")
    R2_BUCKET_CUSTOMER_DOCUMENTS: str = os.getenv("R2_BUCKET_CUSTOMER_DOCUMENTS", "vaisentra-customer-documents")
    R2_BUCKET_DRIVER_DOCUMENTS: str = os.getenv("R2_BUCKET_DRIVER_DOCUMENTS", "vaisentra-driver-documents")
    R2_BUCKET_RIDE_MEDIA: str = os.getenv("R2_BUCKET_RIDE_MEDIA", "vaisentra-ride-media")
    R2_BUCKET_DATABASE_BACKUPS: str = os.getenv("R2_BUCKET_DATABASE_BACKUPS", "vaisentra-database-backups")
    R2_PUBLIC_BASE_URL: str = os.getenv("R2_PUBLIC_BASE_URL", "https://cdn.vaisentratechnologies.in")
    R2_PUBLIC_ASSETS_ENABLED: bool = os.getenv("R2_PUBLIC_ASSETS_ENABLED", "false").lower() in ("1", "true", "yes")

    # Security (JWT Authentication)
    SECRET_KEY: str = os.getenv("SECRET_KEY", "")
    DATA_ENCRYPTION_KEY: Optional[str] = None
    PAYOUT_DESTINATION_ENCRYPTION_KEY: Optional[str] = os.getenv("PAYOUT_DESTINATION_ENCRYPTION_KEY", None)
    PAYOUT_DESTINATION_ENCRYPTION_KEY_PREVIOUS: Optional[str] = os.getenv("PAYOUT_DESTINATION_ENCRYPTION_KEY_PREVIOUS", None)
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "15"))  # 15 minutes short-lived access token
    ADMIN_SESSION_EXPIRE_HOURS: int = max(24, int(os.getenv("ADMIN_SESSION_EXPIRE_HOURS", "24")))  # Minimum 24h persistent admin session
    REFRESH_TOKEN_GRACE_PERIOD_SECONDS: int = int(os.getenv("REFRESH_TOKEN_GRACE_PERIOD_SECONDS", "10"))
    WEBAUTHN_ENABLED: bool = os.getenv("WEBAUTHN_ENABLED", "false").lower() in ("true", "1", "t")
    # Twilio Verify owns OTP expiry and verification-attempt limits. Do not
    # advertise local values that cannot enforce provider-side verification policy.
    OTP_RESEND_COOLDOWN_SECONDS: int = 60

    # Upstash Cloud Redis (In-Memory Cache & Pub/Sub)
    REDIS_URL: Optional[str] = os.getenv("REDIS_URL", None)
    UPSTASH_REDIS_REST_URL: Optional[str] = os.getenv("UPSTASH_REDIS_REST_URL", None)
    UPSTASH_REDIS_REST_TOKEN: Optional[str] = os.getenv("UPSTASH_REDIS_REST_TOKEN", None)

    # Mapbox Web Services Integration (Directions, Geocoding, Matrix & Isochrone)
    MAPBOX_SECRET_TOKEN: Optional[str] = os.getenv("MAPBOX_SECRET_TOKEN", None)
    MAPBOX_PUBLIC_TOKEN: Optional[str] = os.getenv("MAPBOX_PUBLIC_TOKEN", "")
    # Optional self-hosted OpenStreetMap services. No community demo endpoint is
    # configured as a production default.
    OSM_PHOTON_API_URL: Optional[str] = os.getenv("OSM_PHOTON_API_URL", None)
    OSM_PHOTON_API_KEY: Optional[str] = os.getenv("OSM_PHOTON_API_KEY", None)
    # Public HTTPS vector-tile template served through a secured cache/CDN.
    # Example: https://tiles.vaisentratechnologies.in/india/{z}/{x}/{y}
    OSM_VECTOR_TILE_TEMPLATE: Optional[str] = os.getenv("OSM_VECTOR_TILE_TEMPLATE", None)
    VALHALLA_BASE_URL: Optional[str] = os.getenv("VALHALLA_BASE_URL", None)
    VALHALLA_API_KEY: Optional[str] = os.getenv("VALHALLA_API_KEY", None)
    OSRM_ROUTING_BASE_URL: Optional[str] = os.getenv("OSRM_ROUTING_BASE_URL", None)

    # Payments Integration (Razorpay / UPI)
    RAZORPAY_KEY_ID: Optional[str] = os.getenv("RAZORPAY_KEY_ID", None)
    RAZORPAY_KEY_SECRET: Optional[str] = os.getenv("RAZORPAY_KEY_SECRET", None)
    RAZORPAY_WEBHOOK_SECRET: Optional[str] = os.getenv("RAZORPAY_WEBHOOK_SECRET", None)
    RAZORPAY_WEBHOOK_SECRET_PREVIOUS: Optional[str] = os.getenv("RAZORPAY_WEBHOOK_SECRET_PREVIOUS", None)
    RAZORPAY_MERCHANT_ACCOUNT_ID: Optional[str] = os.getenv("RAZORPAY_MERCHANT_ACCOUNT_ID", None)
    RAZORPAYX_ACCOUNT_NUMBER: Optional[str] = os.getenv("RAZORPAYX_ACCOUNT_NUMBER", None)
    PAYOUT_EXECUTION_MODE: str = os.getenv("PAYOUT_EXECUTION_MODE", "MANUAL_TRANSFER")

    # Primary SMS Gateway (Twilio Verify Service)
    SMS_PROVIDER: str = os.getenv("SMS_PROVIDER", "twilio")
    TWILIO_ACCOUNT_SID: str = os.getenv("TWILIO_ACCOUNT_SID", "")
    TWILIO_AUTH_TOKEN: str = os.getenv("TWILIO_AUTH_TOKEN", "")
    TWILIO_VERIFY_SERVICE_SID: str = os.getenv("TWILIO_VERIFY_SERVICE_SID", "")
    TWILIO_API_KEY: Optional[str] = os.getenv("TWILIO_API_KEY", None)
    TWILIO_PHONE_NUMBER: Optional[str] = os.getenv("TWILIO_PHONE_NUMBER", None)
    FCM_CREDENTIALS_PATH: Optional[str] = os.getenv("FCM_CREDENTIALS_PATH", None)
    FIREBASE_CREDENTIALS_PATH: Optional[str] = os.getenv("FIREBASE_CREDENTIALS_PATH", None)
    FIREBASE_SERVICE_ACCOUNT_JSON: Optional[str] = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", None)
    GOOGLE_APPLICATION_CREDENTIALS: Optional[str] = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", None)

    # Push Notifications & Real-Time Dispatch Governance (FCM HTTP v1 + WebSocket)
    PUSH_PROVIDER: str = os.getenv("PUSH_PROVIDER", "fcm")
    DISPATCH_WS_HEARTBEAT_SECONDS: int = int(os.getenv("DISPATCH_WS_HEARTBEAT_SECONDS", "30"))
    DISPATCH_AUTH_REVALIDATION_SECONDS: int = int(os.getenv("DISPATCH_AUTH_REVALIDATION_SECONDS", "30"))
    DISPATCH_OFFER_TIMEOUT_SECONDS: int = int(os.getenv("DISPATCH_OFFER_TIMEOUT_SECONDS", "20"))
    DISPATCH_SAFETY_FALLBACK_SECONDS: int = int(os.getenv("DISPATCH_SAFETY_FALLBACK_SECONDS", "22"))
    DISPATCH_COOLDOWN_SECONDS: int = int(os.getenv("DISPATCH_COOLDOWN_SECONDS", "60"))
    DISPATCH_RECONNECT_BACKOFF_BASE_SECONDS: float = float(os.getenv("DISPATCH_RECONNECT_BACKOFF_BASE_SECONDS", "1.0"))
    DISPATCH_RECONNECT_BACKOFF_MAX_SECONDS: float = float(os.getenv("DISPATCH_RECONNECT_BACKOFF_MAX_SECONDS", "30.0"))
    DISPATCH_SUBSCRIBER_RETRY_LIMIT: int = int(os.getenv("DISPATCH_SUBSCRIBER_RETRY_LIMIT", "5"))

    # Storage
    STORAGE_LOCAL_DIR: str = "./uploads/documents"
    STORAGE_MAX_FILE_SIZE_BYTES: int = 5 * 1024 * 1024  # 5 MB

    # Require a Cloudflare-injected secret header before serving production traffic.
    # Health checks remain exempt; HTTP and WebSocket routes share this policy.
    REQUIRE_EDGE_ORIGIN_AUTH: bool = os.getenv("REQUIRE_EDGE_ORIGIN_AUTH", "false").lower() in ("1", "true", "yes")
    EDGE_ORIGIN_AUTH_TOKEN: Optional[str] = os.getenv("EDGE_ORIGIN_AUTH_TOKEN", None)

    # Staging CORS: comma-separated exact HTTPS origins; never use wildcard domains.
    CORS_ALLOWED_ORIGINS: Optional[str] = None

    # CORS
    BACKEND_CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8080",
        "http://10.0.2.2:8000",  # Android Emulator Host
        "https://e-rickshaw-admin.onrender.com",
        "https://e-rickshaw-api.onrender.com",
        "https://e-rickshaw-z32z.onrender.com",
        "https://vaisentra.github.io"
    ]

    model_config = SettingsConfigDict(
        env_file=None if os.getenv("TESTING") == "1" else [".env", "backend/.env"],
        case_sensitive=True,
        extra="allow"
    )

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        # Normalize and reject unknown environments rather than falling back silently
        self.ENVIRONMENT = (self.ENVIRONMENT or "development").strip().lower()
        if self.ENVIRONMENT not in VALID_ENVIRONMENTS:
            raise ValueError(
                f"CRITICAL CONFIGURATION ERROR: Unrecognized ENVIRONMENT '{self.ENVIRONMENT}'. "
                f"Expected one of: {sorted(VALID_ENVIRONMENTS)}."
            )

        self.OBJECT_STORAGE_BACKEND = (self.OBJECT_STORAGE_BACKEND or "supabase").strip().lower()
        if self.OBJECT_STORAGE_BACKEND not in {"supabase", "r2"}:
            raise ValueError("OBJECT_STORAGE_BACKEND must be either 'supabase' or 'r2'.")
        private_bucket_names = {
            self.R2_BUCKET_CUSTOMER_DOCUMENTS,
            self.R2_BUCKET_DRIVER_DOCUMENTS,
            self.R2_BUCKET_RIDE_MEDIA,
            self.R2_BUCKET_DATABASE_BACKUPS,
        }
        if "" in private_bucket_names or len(private_bucket_names) != 4:
            raise ValueError("Each private R2 bucket must have a distinct, non-empty name.")
        if self.R2_BUCKET_PUBLIC_ASSETS in private_bucket_names:
            raise ValueError("The public R2 assets bucket must be separate from every private bucket.")
        if self.OBJECT_STORAGE_BACKEND == "r2" or self.R2_PUBLIC_ASSETS_ENABLED:
            all_r2_buckets = [self.R2_BUCKET_PUBLIC_ASSETS, *private_bucket_names]
            if any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,62})[a-z0-9]", name or "")
                for name in all_r2_buckets
            ):
                raise ValueError("R2 bucket names must be 3-64 lowercase letters, digits, or hyphens, and start/end with a letter or digit.")
        if self.R2_PUBLIC_ASSETS_ENABLED:
            if self.OBJECT_STORAGE_BACKEND != "r2":
                raise ValueError("R2_PUBLIC_ASSETS_ENABLED requires OBJECT_STORAGE_BACKEND=r2.")
            if not (self.R2_PUBLIC_BASE_URL or "").strip().startswith("https://"):
                raise ValueError("R2_PUBLIC_BASE_URL must be an HTTPS CDN hostname before public assets are enabled.")

        # Normalize Razorpay credentials cleanly across all environments so stray
        # whitespace/newlines from .env or Render dashboards cannot break HMAC or auth.
        for _rzp_field in (
            "RAZORPAY_KEY_ID",
            "RAZORPAY_KEY_SECRET",
            "RAZORPAY_WEBHOOK_SECRET",
            "RAZORPAY_WEBHOOK_SECRET_PREVIOUS",
            "RAZORPAY_MERCHANT_ACCOUNT_ID",
        ):
            _raw_val = getattr(self, _rzp_field, None)
            if isinstance(_raw_val, str):
                _trimmed = _raw_val.strip()
                setattr(self, _rzp_field, _trimmed or None)

        # Testing mode overrides
        if os.getenv("TESTING") == "1":
            if not self.DATABASE_URL or not self.DATABASE_URL.startswith("sqlite"):
                self.DATABASE_URL = "sqlite+aiosqlite:///file:testdb?mode=memory&cache=shared&uri=true"
            if not self.DATABASE_URL_SYNC or not self.DATABASE_URL_SYNC.startswith("sqlite"):
                self.DATABASE_URL_SYNC = "sqlite:///file:testdb?mode=memory&cache=shared&uri=true"
            if not self.SECRET_KEY:
                self.SECRET_KEY = "test-secret-key-for-unit-testing-purposes"
            if not self.PAYOUT_DESTINATION_ENCRYPTION_KEY:
                self.PAYOUT_DESTINATION_ENCRYPTION_KEY = "test-only-payout-destination-key-32-bytes-minimum"
            return self

        # Strict production validation
        if self.ENVIRONMENT in {"production", "staging"}:
            if self.OBJECT_STORAGE_BACKEND == "r2":
                if not re.fullmatch(r"[a-fA-F0-9]{32}", (self.R2_ACCOUNT_ID or "").strip()):
                    raise ValueError("R2_ACCOUNT_ID must be the 32-character Cloudflare account ID when R2 storage is enabled.")
                if not (self.R2_ACCESS_KEY_ID or "").strip() or not (self.R2_SECRET_ACCESS_KEY or "").strip():
                    raise ValueError("R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required when R2 storage is enabled.")
                if self.ENVIRONMENT == "staging" and any(
                    not name.endswith("-qa")
                    for name in (
                        self.R2_BUCKET_PUBLIC_ASSETS,
                        self.R2_BUCKET_CUSTOMER_DOCUMENTS,
                        self.R2_BUCKET_DRIVER_DOCUMENTS,
                        self.R2_BUCKET_RIDE_MEDIA,
                        self.R2_BUCKET_DATABASE_BACKUPS,
                    )
                ):
                    raise ValueError("Staging R2 bucket names must all use the '-qa' suffix to prevent Production data access.")
                if self.ENVIRONMENT == "production" and any(
                    name.endswith("-qa")
                    for name in (
                        self.R2_BUCKET_PUBLIC_ASSETS,
                        self.R2_BUCKET_CUSTOMER_DOCUMENTS,
                        self.R2_BUCKET_DRIVER_DOCUMENTS,
                        self.R2_BUCKET_RIDE_MEDIA,
                        self.R2_BUCKET_DATABASE_BACKUPS,
                    )
                ):
                    raise ValueError("Production R2 configuration must not point at QA buckets.")
            if self.DEBUG:
                raise ValueError("CRITICAL CONFIGURATION ERROR: DEBUG must be False in production.")
            if self.REQUIRE_EDGE_ORIGIN_AUTH and len((self.EDGE_ORIGIN_AUTH_TOKEN or "").strip()) < 64:
                raise ValueError(
                    "CRITICAL CONFIGURATION ERROR: EDGE_ORIGIN_AUTH_TOKEN must contain at least 64 characters when edge origin authentication is enabled."
                )
            if self.ACCESS_TOKEN_EXPIRE_MINUTES < 1 or self.ACCESS_TOKEN_EXPIRE_MINUTES > 60:
                raise ValueError(
                    "CRITICAL CONFIGURATION ERROR: ACCESS_TOKEN_EXPIRE_MINUTES must be between 1 and 60 in production."
                )

            db_url = (self.DATABASE_URL or "").strip()
            db_sync_url = (self.DATABASE_URL_SYNC or "").strip()
            if (
                not db_url
                or not db_url.startswith(("postgresql+asyncpg://",) if self.ENVIRONMENT == "staging" else ("postgresql://", "postgresql+asyncpg://"))
                or _contains_placeholder(db_url)
            ):
                raise ValueError(
                    "CRITICAL CONFIGURATION ERROR: Valid PostgreSQL DATABASE_URL must be provided via environment variables in production."
                )
            if (
                not db_sync_url
                or not db_sync_url.startswith(("postgresql://", "postgresql+psycopg2://", "postgres://"))
                or _contains_placeholder(db_sync_url)
            ):
                raise ValueError(
                    "CRITICAL CONFIGURATION ERROR: Valid PostgreSQL DATABASE_URL_SYNC must be provided via environment variables in production."
                )

            # Staging is a real PostgreSQL environment, never a SQLite/dev-secret fallback.
            if self.ENVIRONMENT == "staging":
                if not (self.SUPABASE_URL or "").strip() or _contains_placeholder(self.SUPABASE_URL):
                    raise ValueError("STAGING CONFIGURATION ERROR: A dedicated QA SUPABASE_URL is required.")
                if not (self.SUPABASE_SERVICE_ROLE_KEY or "").strip() or _contains_placeholder(self.SUPABASE_SERVICE_ROLE_KEY):
                    raise ValueError("STAGING CONFIGURATION ERROR: A dedicated QA SUPABASE_SERVICE_ROLE_KEY is required.")
                redis_url = (self.REDIS_URL or "").strip()
                if not redis_url.startswith(("rediss://", "redis://")) or _contains_placeholder(redis_url):
                    raise ValueError("STAGING CONFIGURATION ERROR: A dedicated QA Upstash REDIS_URL (rediss:// or redis://) is required.")

                cors_origins = [
                    origin.strip()
                    for origin in (self.CORS_ALLOWED_ORIGINS or "").split(",")
                    if origin.strip()
                ]
                if not cors_origins:
                    raise ValueError("STAGING CONFIGURATION ERROR: CORS_ALLOWED_ORIGINS must contain exact QA HTTPS origins.")
                from urllib.parse import urlsplit
                for origin in cors_origins:
                    parsed_origin = urlsplit(origin)
                    if (
                        parsed_origin.scheme != "https"
                        or not parsed_origin.netloc
                        or parsed_origin.path != ""
                        or parsed_origin.query
                        or parsed_origin.fragment
                        or "*" in origin
                    ):
                        raise ValueError(
                            "STAGING CONFIGURATION ERROR: CORS_ALLOWED_ORIGINS entries must be exact HTTPS origins without paths, queries, fragments, or wildcards."
                        )

            secret = (self.SECRET_KEY or "").strip()
            if len(secret) < 32 or secret.lower() in WEAK_SECRET_VALUES or _contains_placeholder(secret):
                raise ValueError(
                    "CRITICAL CONFIGURATION ERROR: A secure SECRET_KEY must be provided via environment variables in production (minimum 32 characters)."
                )

            data_enc_key = (self.DATA_ENCRYPTION_KEY or "").strip()
            if data_enc_key and (len(data_enc_key) < 32 or _contains_placeholder(data_enc_key)):
                raise ValueError(
                    "CRITICAL CONFIGURATION ERROR: DATA_ENCRYPTION_KEY must be at least 32 non-placeholder characters when configured."
                )

            payout_key = (self.PAYOUT_DESTINATION_ENCRYPTION_KEY or "").strip()
            if len(payout_key) < 32 or _contains_placeholder(payout_key):
                raise ValueError("CRITICAL CONFIGURATION ERROR: PAYOUT_DESTINATION_ENCRYPTION_KEY must be configured with at least 32 non-placeholder characters.")
            if hmac.compare_digest(payout_key.encode("utf-8"), secret.encode("utf-8")):
                raise ValueError("CRITICAL CONFIGURATION ERROR: PAYOUT_DESTINATION_ENCRYPTION_KEY must be distinct from SECRET_KEY.")
            prev_payout_key = (self.PAYOUT_DESTINATION_ENCRYPTION_KEY_PREVIOUS or "").strip()
            if prev_payout_key:
                if len(prev_payout_key) < 32 or _contains_placeholder(prev_payout_key):
                    raise ValueError("CRITICAL CONFIGURATION ERROR: PAYOUT_DESTINATION_ENCRYPTION_KEY_PREVIOUS must be at least 32 non-placeholder characters when configured.")
                if hmac.compare_digest(prev_payout_key.encode("utf-8"), secret.encode("utf-8")):
                    raise ValueError("CRITICAL CONFIGURATION ERROR: PAYOUT_DESTINATION_ENCRYPTION_KEY_PREVIOUS must be distinct from SECRET_KEY.")

            if self.ENVIRONMENT == "production":
                rzp_key_id = (self.RAZORPAY_KEY_ID or "").strip()
                if not rzp_key_id.startswith("rzp_live_") or len(rzp_key_id) < 18 or _contains_placeholder(rzp_key_id):
                    raise ValueError(
                        "CRITICAL CONFIGURATION ERROR: A valid Live RAZORPAY_KEY_ID (rzp_live_*) must be configured in production."
                    )

                rzp_key_secret = (self.RAZORPAY_KEY_SECRET or "").strip()
                if len(rzp_key_secret) < 16 or _contains_placeholder(rzp_key_secret):
                    raise ValueError(
                        "CRITICAL CONFIGURATION ERROR: A valid RAZORPAY_KEY_SECRET must be configured in production."
                    )

                rzp_webhook_secret = (self.RAZORPAY_WEBHOOK_SECRET or "").strip()
                if len(rzp_webhook_secret) < 16 or _contains_placeholder(rzp_webhook_secret):
                    raise ValueError(
                        "CRITICAL CONFIGURATION ERROR: A valid RAZORPAY_WEBHOOK_SECRET must be configured in production."
                    )

                if hmac.compare_digest(rzp_key_secret.encode("utf-8"), rzp_webhook_secret.encode("utf-8")):
                    raise ValueError(
                        "CRITICAL CONFIGURATION ERROR: RAZORPAY_WEBHOOK_SECRET must be distinct from RAZORPAY_KEY_SECRET in production."
                    )

                rzp_prev_wh_secret = (self.RAZORPAY_WEBHOOK_SECRET_PREVIOUS or "").strip()
                if rzp_prev_wh_secret:
                    if len(rzp_prev_wh_secret) < 16 or _contains_placeholder(rzp_prev_wh_secret):
                        raise ValueError(
                            "CRITICAL CONFIGURATION ERROR: RAZORPAY_WEBHOOK_SECRET_PREVIOUS must be at least 16 characters when configured."
                        )
                    if hmac.compare_digest(rzp_key_secret.encode("utf-8"), rzp_prev_wh_secret.encode("utf-8")):
                        raise ValueError(
                            "CRITICAL CONFIGURATION ERROR: RAZORPAY_WEBHOOK_SECRET_PREVIOUS must be distinct from RAZORPAY_KEY_SECRET."
                        )

                merchant_acct = (self.RAZORPAY_MERCHANT_ACCOUNT_ID or "").strip()
                if not merchant_acct or not merchant_acct.startswith("acc_") or len(merchant_acct) < 14 or _contains_placeholder(merchant_acct):
                    raise ValueError(
                        "CRITICAL CONFIGURATION ERROR: A valid RAZORPAY_MERCHANT_ACCOUNT_ID (acc_*) is required in production."
                    )

            else:
                if self.ENVIRONMENT == "staging":
                    # QA may run without payments configured; if enabled, only Razorpay Test Mode is accepted.
                    qa_key_id = (self.RAZORPAY_KEY_ID or "").strip()
                    qa_key_secret = (self.RAZORPAY_KEY_SECRET or "").strip()
                    if qa_key_id.startswith("rzp_live_"):
                        raise ValueError("STAGING CONFIGURATION ERROR: Razorpay Live credentials are forbidden in staging.")
                    if qa_key_id and (not qa_key_id.startswith("rzp_test_") or len(qa_key_id) < 18 or _contains_placeholder(qa_key_id)):
                        raise ValueError("STAGING CONFIGURATION ERROR: RAZORPAY_KEY_ID must be a valid rzp_test_* key when configured.")
                    if bool(qa_key_id) != bool(qa_key_secret):
                        raise ValueError("STAGING CONFIGURATION ERROR: Razorpay Test Key ID and Key Secret must be configured together.")
                    if qa_key_secret and (len(qa_key_secret) < 16 or _contains_placeholder(qa_key_secret)):
                        raise ValueError("STAGING CONFIGURATION ERROR: Invalid Razorpay Test Key Secret.")
                    if self.PAYOUT_EXECUTION_MODE.strip().upper() != "MANUAL_TRANSFER":
                        raise ValueError("STAGING CONFIGURATION ERROR: Payout execution must remain MANUAL_TRANSFER.")
        else:
            # Safe development defaults when .env is absent
            if not self.DATABASE_URL:
                self.DATABASE_URL = "sqlite+aiosqlite:///./dev.db"
            if not self.DATABASE_URL_SYNC:
                self.DATABASE_URL_SYNC = "sqlite:///./dev.db"
            if not self.SECRET_KEY:
                self.SECRET_KEY = "dev-insecure-secret-key-change-in-production"

        return self

settings = Settings()
if os.getenv("TESTING") == "1":
    settings.DATABASE_URL = "sqlite+aiosqlite:///file:testdb?mode=memory&cache=shared&uri=true"
    settings.DATABASE_URL_SYNC = "sqlite:///file:testdb?mode=memory&cache=shared&uri=true"
    settings.REDIS_URL = None

