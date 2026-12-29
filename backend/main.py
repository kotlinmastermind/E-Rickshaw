from contextlib import asynccontextmanager
import asyncio
import json
import logging
import os
import secrets
import time
import uuid
from typing import Optional
from urllib.parse import unquote
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from backend.core.config import settings
from backend.core.worker_logging import worker_logger
from backend.infrastructure.database.session import init_db, async_session_maker
from backend.infrastructure.database.resilience import (
    create_database_ready_session,
    DatabaseSessionUnavailable,
)
from backend.infrastructure.http.client import close_http_client
from backend.domain.models import VehicleCategory, User, AdminRole, AdminUserRole
from backend.domain.models.extended_models import AdministrativeAuditLog
from backend.infrastructure.security.crypto import hash_password, validate_password_strength
from backend.infrastructure.telemetry.crash_reporter import crash_reporter
from backend.domain.state_machine.ride_state_machine import RideTransitionError
from backend.api.routes import (
    auth, customer, customer_kyc, driver, vehicles, location,
    fares, rides, payments, admin, ws, health,
    wallets, promos, support, chat, favorites, pools, user_governance,
    safety, loyalty_feedback, driver_onboarding, driver_safety, driver_financials, driver_inspection,
    notifications, analytics_bi, dispatch, corporate, audio_recording, gift_cards
)
from sqlalchemy import func, select

from backend.api.routes import fleet, tracking_public
from backend.application.services.sla_escalation_service import SlaEscalationService
from backend.application.services.driver_incentive_service import DriverIncentiveService
from backend.application.services.payment_reconciliation_service import run_payment_reconciliation_loop
from backend.application.services.smart_dispatch_service import run_dispatch_expiry_reaper_loop
from backend.application.services.india_district_import_job_service import run_india_district_import_worker_loop

async def _run_sla_escalation_worker():
    """Background worker evaluating SLA breaches every 60 seconds."""
    while True:
        try:
            async with async_session_maker() as session:
                await SlaEscalationService(session).execute_escalation_cycle()
        except asyncio.CancelledError:
            raise
        except Exception:
            worker_logger.exception("SLA Escalation worker cycle failed")
        await asyncio.sleep(60)

async def _run_driver_incentives_worker():
    """Background worker running night settlement for Driver daily targets in Asia/Kolkata."""
    while True:
        retry_after_connection_failure = False
        try:
            # Establish and warm the DB connection before any settlement queries run.
            # A transient TLS reset here is safe to retry; the settlement itself is
            # executed exactly once after a usable session has been obtained.
            session = await create_database_ready_session(
                async_session_maker,
                logger=worker_logger,
                worker_name="driver-incentives",
            )
            try:
                result = await DriverIncentiveService(session).settle_daily_targets()
            finally:
                await session.close()
            worker_logger.info(
                "DRIVER_INCENTIVE_CYCLE_COMPLETE drivers_awarded=%s",
                result.get("drivers_awarded", 0),
            )
        except asyncio.CancelledError:
            raise
        except DatabaseSessionUnavailable:
            retry_after_connection_failure = True
            worker_logger.exception("DRIVER_INCENTIVE_DB_BOOTSTRAP_FAILED exhausted_retries=true")
        except Exception:
            worker_logger.exception("DRIVER_INCENTIVE_CYCLE_FAILED")
        # Keep the normal hourly schedule after a successful cycle. A connection
        # bootstrap failure gets a short retry window rather than waiting an hour.
        await asyncio.sleep(300 if retry_after_connection_failure else 3600)

logger = logging.getLogger(__name__)

async def _run_worker_after_startup_delay(worker_factory, delay_seconds: float) -> None:
    """Spread first DB work across startup instead of opening every worker connection at once."""
    worker_name = getattr(worker_factory, "__name__", type(worker_factory).__name__)
    if delay_seconds > 0:
        await asyncio.sleep(delay_seconds)
    worker_logger.info(
        "BACKGROUND_WORKER_START worker=%s startup_delay_seconds=%.1f",
        worker_name,
        delay_seconds,
    )
    await worker_factory()




async def _dispatch_scheduled_broadcasts():
    """Process due notifications while this API worker is running."""
    while True:
        try:
            async with async_session_maker() as session:
                from backend.application.services.notification_service import NotificationService
                await NotificationService(session).process_due()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled notification dispatch cycle failed")
        await asyncio.sleep(30)

async def _seed_baseline_data():
    """Resiliently initialize database tables and baseline data with retries."""
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            # Initialize database tables
            await init_db()
            # Verify live Supabase database connectivity & check available vehicle categories
            async with async_session_maker() as session:
                cat_count_stmt = select(VehicleCategory)
                cat_res = await session.execute(cat_count_stmt)
                existing_cats = cat_res.scalars().all()
                logger.info("Connected to Supabase PostgreSQL: Loaded %d live vehicle categories directly from database.", len(existing_cats))

                # Seed / Sync Root Admin & Super Administrator role unconditionally
                # 1. Ensure Super Administrator Role exists
                stmt = select(AdminRole).where(AdminRole.name == "Super Administrator")
                res = await session.execute(stmt)
                super_role = res.scalar_one_or_none()
                if not super_role:
                    super_role = AdminRole(
                        id=str(uuid.uuid4()),
                        name="Super Administrator",
                        description="Unrestricted access across all operational, financial and governance desks.",
                        is_superuser=True
                    )
                    session.add(super_role)
                    await session.flush()

                # 2. Explicit, non-destructive initial administrator bootstrap (never resets existing credentials)
                legacy_initial_pwd = os.getenv("ADMIN_INITIAL_PASSWORD")
                if legacy_initial_pwd and legacy_initial_pwd.strip() == "Admin@1234":
                    raise RuntimeError("SECURITY ERROR: Insecure default ADMIN_INITIAL_PASSWORD cannot be used.")

                bootstrap_email = (os.getenv("BOOTSTRAP_ADMIN_EMAIL") or "").strip().lower()
                bootstrap_pwd = os.getenv("BOOTSTRAP_ADMIN_PASSWORD") or ""
                bootstrap_phone = (os.getenv("BOOTSTRAP_ADMIN_PHONE") or "").strip()
                bootstrap_name = (os.getenv("BOOTSTRAP_ADMIN_NAME") or "Platform Administrator").strip()

                if any([bootstrap_email, bootstrap_pwd, bootstrap_phone]):
                    if not (bootstrap_email and bootstrap_pwd):
                        raise RuntimeError(
                            "BOOTSTRAP_ADMIN_EMAIL and BOOTSTRAP_ADMIN_PASSWORD must both be set for initial admin provisioning."
                        )
                    if bootstrap_pwd.strip() == "Admin@1234" or len(bootstrap_pwd) < 12:
                        raise RuntimeError(
                            "BOOTSTRAP_ADMIN_PASSWORD must be at least 12 characters and not a default password."
                        )
                    validate_password_strength(bootstrap_pwd)

                    existing_by_email = (
                        await session.execute(select(User).where(User.email == bootstrap_email))
                    ).scalar_one_or_none()
                    if existing_by_email:
                        if (existing_by_email.role or "").lower() != "admin":
                            raise RuntimeError(
                                "Refusing to elevate existing non-admin account via startup bootstrap."
                            )
                        logger.info(
                            "Bootstrap administrator '%s' already exists; preserving existing password and MFA configuration.",
                            bootstrap_email,
                        )
                    else:
                        admin_count = (
                            await session.execute(select(func.count(User.id)).where(User.role == "admin"))
                        ).scalar_one() or 0
                        if admin_count > 0:
                            logger.info(
                                "Administrator account(s) already exist; skipping startup bootstrap for '%s'.",
                                bootstrap_email,
                            )
                        else:
                            if not bootstrap_phone:
                                raise RuntimeError(
                                    "BOOTSTRAP_ADMIN_PHONE must be provided when provisioning the initial administrator account."
                                )
                            existing_by_phone = (
                                await session.execute(select(User).where(User.phone_number == bootstrap_phone))
                            ).scalar_one_or_none()
                            if existing_by_phone:
                                raise RuntimeError(
                                    "Refusing to overwrite or elevate existing account matching BOOTSTRAP_ADMIN_PHONE."
                                )
                            admin_user = User(
                                id=str(uuid.uuid4()),
                                phone_number=bootstrap_phone,
                                email=bootstrap_email,
                                full_name=bootstrap_name,
                                role="admin",
                                is_active=True,
                                is_verified=True,
                                email_verified=True,
                                mfa_enabled=False,
                                mfa_secret=None,
                                password_hash=hash_password(bootstrap_pwd),
                            )
                            session.add(admin_user)
                            await session.flush()

                            session.add(AdminUserRole(user_id=admin_user.id, role_id=super_role.id))
                            session.add(
                                AdministrativeAuditLog(
                                    admin_user_id=admin_user.id,
                                    action="ADMIN_BOOTSTRAP_PROVISIONED",
                                    target_resource="user",
                                    target_id=admin_user.id,
                                    changes_json=json.dumps(
                                        {
                                            "email": bootstrap_email,
                                            "role": "admin",
                                            "mfa_enrolled": False,
                                            "source": "explicit_env_bootstrap",
                                        }
                                    ),
                                )
                            )
                            logger.info(
                                "Provisioned initial administrator account '%s' with per-account MFA enrollment required.",
                                bootstrap_email,
                            )

                await session.commit()
            logger.info("Database initialization and baseline seeding completed successfully.")
            return True
        except (RuntimeError, ValueError):
            logger.critical("Security or bootstrap configuration validation failed during startup.", exc_info=True)
            raise
        except Exception as exc:
            logger.warning("Database startup init/seed attempt %d/%d failed: %s", attempt, max_retries, exc)
            if attempt < max_retries:
                await asyncio.sleep(1.5 * attempt)
            else:
                if settings.ENVIRONMENT in {"production", "staging"}:
                    logger.critical(
                        "Database unavailable during %s startup; aborting boot safely.",
                        settings.ENVIRONMENT,
                        exc_info=True,
                    )
                    raise
                logger.error("Database connection unavailable during startup lifespan. Application starting in degraded mode.", exc_info=True)
                return False

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.validate_production_security()
    # Initialize database tables with retry protection
    await _seed_baseline_data()

    # Explicit, temporary one-shot Production R2 credential/transport smoke test.
    # It runs only when the Render flag is deliberately enabled and never changes
    # the active storage backend. Failures are logged but do not block Supabase API
    # startup because R2 is still opt-in.
    smoke_flag = (os.getenv("R2_PRODUCTION_SMOKE_RUN_ON_START") or "").strip().lower()
    if smoke_flag in {"1", "true", "yes"}:
        if settings.ENVIRONMENT != "production" or settings.OBJECT_STORAGE_BACKEND != "supabase":
            logger.error(
                "R2_PRODUCTION_SMOKE_REFUSED environment=%s backend=%s",
                settings.ENVIRONMENT,
                settings.OBJECT_STORAGE_BACKEND,
            )
        else:
            try:
                from backend.integrations.storage.r2_production_smoke_test import run_production_smoke_test
                await run_production_smoke_test()
            except Exception as exc:
                logger.error(
                    "R2_PRODUCTION_SMOKE_FAILED exception_type=%s; application continues on the existing Supabase backend",
                    type(exc).__name__,
                )
            try:
                from backend.integrations.storage.r2_production_smoke_test import audit_legacy_local_files
                await audit_legacy_local_files()
            except Exception as exc:
                logger.error(
                    "LEGACY_LOCAL_FILE_AUDIT_FAILED exception_type=%s; no stored file references were modified",
                    type(exc).__name__,
                )

    # One-shot real Production Supabase Storage roundtrip. Disabled by default;
    # the flag must be explicitly enabled for a controlled verification deployment.
    supabase_storage_smoke_flag = (
        os.getenv("SUPABASE_STORAGE_SMOKE_RUN_ON_START") or ""
    ).strip().lower()
    if supabase_storage_smoke_flag in {"1", "true", "yes"}:
        if settings.ENVIRONMENT != "production" or settings.OBJECT_STORAGE_BACKEND != "supabase":
            message = (
                "SUPABASE_STORAGE_SMOKE_REFUSED "
                f"environment={settings.ENVIRONMENT} backend={settings.OBJECT_STORAGE_BACKEND}"
            )
            print(message, flush=True)
            logger.error(message)
        else:
            try:
                from backend.integrations.storage.supabase_production_smoke_test import (
                    run_supabase_storage_smoke_test,
                )
                await run_supabase_storage_smoke_test()
            except Exception as exc:
                message = (
                    "SUPABASE_STORAGE_SMOKE_FAILED "
                    f"exception_type={type(exc).__name__}; application continues on the existing Supabase backend"
                )
                print(message, flush=True)
                logger.error(message)

    run_workers_env = os.getenv("RUN_BACKGROUND_WORKERS")
    if run_workers_env is not None:
        start_workers = run_workers_env.strip().lower() in ("1", "true", "yes")
    else:
        start_workers = os.getenv("TESTING") != "1"

    worker_tasks: list[asyncio.Task] = []
    if start_workers:
        worker_logger.info(
            "BACKGROUND_WORKERS_ENABLED environment=%s testing=%s",
            settings.ENVIRONMENT,
            os.getenv("TESTING", "0"),
        )
        # In multi-worker production, acquire a soft leader lease when Redis is connected
        # so periodic sweepers don't stampede across 4 Gunicorn workers simultaneously.
        worker_leader_token = None
        is_leader = True
        try:
            from backend.infrastructure.cache.redis_client import redis_client
            if (getattr(settings, "ENVIRONMENT", "") or "").strip().lower() == "production":
                worker_leader_token = f"workers-{os.getpid()}"
                is_leader = await redis_client.acquire_lock("vaisentra:bg_workers:leader", worker_leader_token, timeout_seconds=120)
        except Exception as exc:
            is_leader = True
            worker_logger.warning(
                "BACKGROUND_WORKER_LEADER_ELECTION_ERROR exception_type=%s; proceeding with existing single-process fallback",
                type(exc).__name__,
            )

        worker_logger.info(
            "BACKGROUND_WORKER_LEADER_ELECTION_RESULT is_leader=%s redis_lease_requested=%s",
            is_leader,
            worker_leader_token is not None,
        )
        if is_leader:
            worker_tasks = [
                asyncio.create_task(
                    _run_worker_after_startup_delay(_dispatch_scheduled_broadcasts, 0),
                    name="scheduled-in-app-broadcasts",
                ),
                asyncio.create_task(
                    _run_worker_after_startup_delay(_run_sla_escalation_worker, 3),
                    name="sla-escalations",
                ),
                asyncio.create_task(
                    _run_worker_after_startup_delay(run_payment_reconciliation_loop, 6),
                    name="payment-reconciliation",
                ),
                asyncio.create_task(
                    _run_worker_after_startup_delay(_run_driver_incentives_worker, 9),
                    name="driver-incentives",
                ),
                asyncio.create_task(
                    _run_worker_after_startup_delay(run_dispatch_expiry_reaper_loop, 12),
                    name="dispatch-expiry-reaper",
                ),
                asyncio.create_task(
                    _run_worker_after_startup_delay(run_india_district_import_worker_loop, 15),
                    name="india-district-import-worker",
                ),
            ]
        else:
            worker_logger.info(
                "BACKGROUND_WORKERS_SKIPPED reason=leader_lease_not_acquired"
            )
    else:
        worker_logger.info("BACKGROUND_WORKERS_DISABLED")
    try:
        yield
    finally:
        for t in worker_tasks:
            t.cancel()
        for t in worker_tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        await close_http_client()

app = FastAPI(
    title=settings.PROJECT_NAME,
    version="1.0.0",
    description="Production-grade API for VAISENTRA MOBILITY.",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)

SWAGGER_UI_JS_URL = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/swagger-ui-bundle.js"
SWAGGER_UI_CSS_URL = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/swagger-ui.css"
SWAGGER_UI_JS_SRI = "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"
SWAGGER_UI_CSS_SRI = "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"


@app.get("/docs", include_in_schema=False)
async def swagger_ui_documentation():
    """Serve Swagger UI with pinned CDN assets, SRI and a per-response nonce."""
    nonce = secrets.token_urlsafe(24)
    page = get_swagger_ui_html(
        openapi_url=app.openapi_url or "/openapi.json",
        title=f"{settings.PROJECT_NAME} API documentation",
        swagger_js_url=SWAGGER_UI_JS_URL,
        swagger_css_url=SWAGGER_UI_CSS_URL,
        swagger_favicon_url=None,
        oauth2_redirect_url="/docs/oauth2-redirect",
    )
    html = page.body.decode("utf-8")
    html = html.replace(
        f'<link type="text/css" rel="stylesheet" href="{SWAGGER_UI_CSS_URL}">',
        f'<link type="text/css" rel="stylesheet" href="{SWAGGER_UI_CSS_URL}" '
        f'integrity="{SWAGGER_UI_CSS_SRI}" crossorigin="anonymous">',
    )
    html = html.replace(
        f'<script src="{SWAGGER_UI_JS_URL}"></script>',
        f'<script src="{SWAGGER_UI_JS_URL}" integrity="{SWAGGER_UI_JS_SRI}" '
        f'crossorigin="anonymous"></script>',
    )
    html = html.replace("<script>", f'<script nonce="{nonce}">')
    csp = (
        "default-src 'none'; "
        f"script-src 'self' 'nonce-{nonce}' https://cdn.jsdelivr.net; "
        "style-src 'self' https://cdn.jsdelivr.net; "
        "style-src-attr 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self' data: https://cdn.jsdelivr.net; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'; "
        "form-action 'self'"
    )
    return HTMLResponse(
        content=html,
        headers={"Content-Security-Policy": csp, "Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


@app.get("/docs/oauth2-redirect", include_in_schema=False)
async def swagger_ui_oauth2_redirect():
    """Provide the Swagger OAuth redirect page with a nonce-only inline script."""
    nonce = secrets.token_urlsafe(24)
    page = get_swagger_ui_oauth2_redirect_html()
    html = page.body.decode("utf-8").replace("<script>", f'<script nonce="{nonce}">')
    csp = (
        "default-src 'none'; "
        f"script-src 'nonce-{nonce}'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    )
    return HTMLResponse(
        content=html,
        headers={"Content-Security-Policy": csp, "Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )


_SENSITIVE_PATH_COMPONENTS = {
    ".git", ".hg", ".svn", ".bzr", ".ssh", ".aws",
    ".htaccess", ".htpasswd", "id_rsa", "id_ed25519",
    "authorized_keys", "known_hosts",
}
_SENSITIVE_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")


def _is_sensitive_file_path(path: str) -> bool:
    """Identify secret, VCS, SSH and private-key paths before SPA fallback routing."""
    decoded = path or ""
    # Decode repeatedly to handle encoded dotfile names without changing the routed URL.
    for _ in range(2):
        next_value = unquote(decoded)
        if next_value == decoded:
            break
        decoded = next_value

    components = [part.casefold() for part in decoded.replace("\\", "/").split("/") if part]
    for component in components:
        if (
            component == ".env"
            or component.startswith(".env.")
            or component.startswith(".env-")
            or component in _SENSITIVE_PATH_COMPONENTS
            or component.endswith(_SENSITIVE_FILE_SUFFIXES)
            or component.endswith((".bak", ".old", ".orig", "~"))
        ):
            return True
    return False


@app.middleware("http")
async def reject_sensitive_file_paths(request: Request, call_next):
    """Never let an unknown-path SPA fallback turn a secret-file probe into HTTP 200."""
    if _is_sensitive_file_path(request.url.path):
        try:
            from backend.infrastructure.security.security_events import emit_security_event

            emit_security_event(
                request,
                event_type="sensitive_path_probe",
                status_code=404,
            )
        except Exception:
            logger.exception("Failed to emit sensitive-path security event")
        return JSONResponse(
            status_code=404,
            content={"detail": "Not Found"},
            headers={"Cache-Control": "no-store"},
        )
    return await call_next(request)

# Response compression for payloads >= 1000 bytes
app.add_middleware(GZipMiddleware, minimum_size=1000)

# CORS Configuration — exact origins for managed environments.
# Staging must never inherit broad hosted-domain regex allowances.
_is_managed_env = settings.ENVIRONMENT in {"production", "staging"}
_cors_origins = (
    [origin.strip() for origin in (settings.CORS_ALLOWED_ORIGINS or "").split(",") if origin.strip()]
    if settings.ENVIRONMENT == "staging"
    else list(settings.BACKEND_CORS_ORIGINS)
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_origin_regex=None if _is_managed_env else r"https?://(localhost|127\.0\.0\.1)(:\d+)?|https://.*(\.onrender\.com|\.github\.io)",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Correlation-ID", "X-Request-ID"],
)

ADMIN_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://unpkg.com https://api.mapbox.com; "
    "style-src 'self' 'unsafe-inline' https://unpkg.com https://fonts.googleapis.com https://api.mapbox.com; "
    "worker-src 'self' blob:; "
    "child-src 'self' blob:; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob: https:; "
    "connect-src 'self' ws: wss: https:; "
    "object-src 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)

def _apply_security_headers(request: Request, response) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), geolocation=(self), usb=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")

    # HSTS is emitted only in managed environments. Browsers ignore it over
    # plain HTTP; one year is used without includeSubDomains until every
    # subdomain has been independently verified for HTTPS.
    if settings.ENVIRONMENT in {"production", "staging"}:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000"
        )

    path = request.url.path
    content_type = (response.headers.get("content-type") or "").lower()
    if path in {"/docs", "/docs/oauth2-redirect", "/openapi.json"}:
        response.headers.setdefault("Cache-Control", "no-store, private")
        response.headers.setdefault("Pragma", "no-cache")
    if "text/html" in content_type and not path.startswith(("/docs", "/redoc", "/track/share")):
        response.headers.setdefault("Content-Security-Policy", ADMIN_CSP_HEADER)

    # Authentication, administration, KYC, document and payment responses
    # contain account or personal data and must never be stored by shared caches.
    sensitive_path = (
        path.startswith(("/api/v1/auth", "/api/v1/admin", "/api/v1/payments"))
        or "/kyc" in path
        or "/documents" in path
    )
    if sensitive_path:
        response.headers.setdefault("Cache-Control", "no-store, private")
        response.headers.setdefault("Pragma", "no-cache")

    rl_headers = getattr(request.state, "rate_limit_headers", None)
    if isinstance(rl_headers, dict):
        for k, v in rl_headers.items():
            response.headers[k] = str(v)

# Feature 455 & 467: Request correlation ID & route latency tracking middleware
@app.middleware("http")
async def correlation_and_telemetry_middleware(request: Request, call_next):
    supplied_correlation_id = (
        request.headers.get("X-Correlation-ID")
        or request.headers.get("X-Request-ID")
        or ""
    ).strip()
    # Never reflect unbounded or control-character-bearing client values into logs.
    correlation_id = (
        supplied_correlation_id
        if 1 <= len(supplied_correlation_id) <= 64
        and supplied_correlation_id.isascii()
        and all(ch.isalnum() or ch in "-_." for ch in supplied_correlation_id)
        else f"corr-{uuid.uuid4().hex[:12]}"
    )
    request.state.correlation_id = correlation_id
    start_time = time.perf_counter()

    from backend.infrastructure.security.edge_auth import (
        EDGE_AUTH_HEALTH_PATHS,
        is_trusted_edge_request,
    )
    if (
        request.url.path not in EDGE_AUTH_HEALTH_PATHS
        and not is_trusted_edge_request(request.headers)
    ):
        try:
            from backend.infrastructure.security.security_events import emit_security_event

            emit_security_event(
                request,
                event_type="untrusted_origin_request",
                status_code=403,
                severity="high",
            )
        except Exception:
            logger.exception("Failed to emit untrusted-origin security event")
        denied_response = JSONResponse(
            status_code=403,
            content={"detail": "Request must pass through the trusted edge."},
            headers={
                "X-Correlation-ID": correlation_id,
                "Cache-Control": "no-store",
            },
        )
        _apply_security_headers(request, denied_response)
        return denied_response

    from backend.infrastructure.security.intrusion_detection import enforce_intrusion_block, observe_security_response
    blocked_response = await enforce_intrusion_block(request)
    if blocked_response is not None:
        blocked_response.headers["X-Correlation-ID"] = correlation_id
        _apply_security_headers(request, blocked_response)
        return blocked_response

    try:
        response = await call_next(request)
    except Exception as exc:
        duration_ms = (time.perf_counter() - start_time) * 1000.0
        logger.exception("Unhandled error on %s %s (corr=%s)", request.method, request.url.path, correlation_id)
        try:
            crash_reporter.capture_exception(
                exc,
                extra_context={"method": request.method, "path": request.url.path},
                correlation_id=correlation_id,
            )
        except Exception:
            pass
        error_response = JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "ERR_INTERNAL_SERVER_ERROR",
                    "message": "An internal error occurred. Please contact E-Rickshaw Support Concierge.",
                    "correlation_id": correlation_id,
                    "path": request.url.path,
                    "status_code": 500
                }
            },
            headers={
                "X-Correlation-ID": correlation_id,
                "X-Response-Time-Ms": f"{duration_ms:.2f}",
                "X-Content-Type-Options": "nosniff",
            }
        )
        _apply_security_headers(request, error_response)
        return error_response
    if response.status_code in {401, 403, 429}:
        try:
            from backend.infrastructure.security.security_events import emit_security_event

            event_type = {
                401: "authentication_failure",
                403: "authorization_denied",
                429: "rate_limit_exceeded",
            }[response.status_code]
            emit_security_event(
                request,
                event_type=event_type,
                status_code=response.status_code,
            )
        except Exception:
            # Security telemetry must not make the application unavailable.
            logger.exception("Failed to emit security event (corr=%s)", correlation_id)

    try:
        await observe_security_response(request, response.status_code)
    except Exception:
        # Detection must never make normal request handling unavailable.
        logger.exception("Intrusion detection middleware failed (corr=%s)", correlation_id)

    duration_ms = (time.perf_counter() - start_time) * 1000.0
    response.headers["X-Correlation-ID"] = correlation_id
    response.headers["X-Response-Time-Ms"] = f"{duration_ms:.2f}"
    _apply_security_headers(request, response)
    return response

# Custom exception handler for Ride State Machine violations
@app.exception_handler(RideTransitionError)
async def ride_transition_exception_handler(request: Request, exc: RideTransitionError):
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={
            "error": "StateTransitionProhibited",
            "message": exc.message,
            "current_status": exc.current_status,
            "target_status": exc.target_status,
            "actor": exc.actor
        }
    )

# Register API v1 Routers
app.include_router(health.router)
app.include_router(auth.router, prefix=settings.API_V1_STR)
app.include_router(customer.router, prefix=settings.API_V1_STR)
app.include_router(customer_kyc.router, prefix=settings.API_V1_STR)
app.include_router(driver.router, prefix=settings.API_V1_STR)
app.include_router(vehicles.router, prefix=settings.API_V1_STR)
app.include_router(location.router, prefix=settings.API_V1_STR)
app.include_router(fares.router, prefix=settings.API_V1_STR)
app.include_router(rides.router, prefix=settings.API_V1_STR)
app.include_router(payments.router, prefix=settings.API_V1_STR)
app.include_router(admin.router, prefix=settings.API_V1_STR)
app.include_router(admin.router, prefix="")
app.include_router(notifications.router, prefix=settings.API_V1_STR)
app.include_router(notifications.admin_router, prefix=settings.API_V1_STR)
app.include_router(ws.router, prefix=settings.API_V1_STR)
app.include_router(wallets.router, prefix=settings.API_V1_STR)
app.include_router(promos.router, prefix=settings.API_V1_STR)
app.include_router(support.router, prefix=settings.API_V1_STR)
app.include_router(chat.router, prefix=settings.API_V1_STR)
app.include_router(favorites.router, prefix=settings.API_V1_STR)
app.include_router(pools.router, prefix=settings.API_V1_STR)
app.include_router(user_governance.router, prefix=settings.API_V1_STR)
app.include_router(safety.router, prefix=settings.API_V1_STR)
app.include_router(loyalty_feedback.router, prefix=settings.API_V1_STR)
app.include_router(driver_onboarding.router, prefix=settings.API_V1_STR)
app.include_router(driver_inspection.router, prefix=settings.API_V1_STR)
app.include_router(driver_safety.router, prefix=settings.API_V1_STR)
app.include_router(driver_financials.router, prefix=settings.API_V1_STR)
app.include_router(analytics_bi.router, prefix=settings.API_V1_STR)
app.include_router(dispatch.router, prefix=settings.API_V1_STR)
app.include_router(corporate.router, prefix=settings.API_V1_STR)
app.include_router(audio_recording.router, prefix=settings.API_V1_STR)
app.include_router(gift_cards.router, prefix=settings.API_V1_STR)
app.include_router(fleet.router, prefix=settings.API_V1_STR)
app.include_router(tracking_public.router)

# --- Dynamic Admin Web Panel Hosting on Render ---
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(os.path.join(STATIC_DIR, "avatars"), exist_ok=True)
if os.path.exists(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

STATIC_ADMIN_DIR = os.path.join(os.path.dirname(__file__), "static", "admin")
if os.path.exists(STATIC_ADMIN_DIR):
    assets_dir = os.path.join(STATIC_ADMIN_DIR, "assets")
    if os.path.exists(assets_dir):
        app.mount("/assets", StaticFiles(directory=assets_dir), name="admin_assets")
        app.mount("/admin/assets", StaticFiles(directory=assets_dir), name="admin_nested_assets")

SPA_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}

STATIC_ASSET_EXTENSIONS = (
    ".js", ".css", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif",
    ".ico", ".woff", ".woff2", ".ttf", ".eot", ".map", ".json", ".txt", ".xml"
)

def _resolve_safe_admin_file(relative_path: str) -> Optional[str]:
    """Resolve a path strictly inside STATIC_ADMIN_DIR, returning None on traversal or missing file."""
    if not relative_path:
        return None
    base_dir = os.path.realpath(STATIC_ADMIN_DIR)
    candidate = os.path.realpath(os.path.join(base_dir, relative_path))
    try:
        if os.path.commonpath([base_dir, candidate]) != base_dir or candidate == base_dir:
            return None
    except ValueError:
        return None
    return candidate if os.path.isfile(candidate) else None


@app.get("/admin", include_in_schema=False)
@app.get("/admin/{full_path:path}", include_in_schema=False)
async def serve_admin_panel(full_path: str = ""):
    """Dynamically serve the Luxury Admin Panel SPA from Render without route collisions."""
    norm = full_path.strip("/")

    # 1. Unknown or sub-path API requests must return JSON 404
    if norm.startswith(("api/", "api", "v1/")) or norm.startswith("admin/api"):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    # 2. Missing static assets must return 404 rather than index.html
    if norm.startswith("assets/") or norm.endswith(STATIC_ASSET_EXTENSIONS):
        asset_file = _resolve_safe_admin_file(norm)
        if asset_file:
            return FileResponse(asset_file)
        return JSONResponse(status_code=404, content={"detail": "Asset not found"})

    # 3. Serve SPA entry point for valid frontend routing
    index_file = os.path.join(STATIC_ADMIN_DIR, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file, headers=SPA_NO_CACHE_HEADERS)
    return HTMLResponse("<h1>Luxury Admin Panel initializing on Render...</h1>", status_code=200)

@app.get("/", tags=["Root"])
async def root(request: Request):
    """Welcome and API discovery root endpoint or Admin Panel SPA for web browsers."""
    accept = request.headers.get("accept", "")
    index_file = os.path.join(STATIC_ADMIN_DIR, "index.html")
    # If a browser requests the root URL, dynamically serve the Admin Panel SPA
    if "text/html" in accept and os.path.exists(index_file):
        return FileResponse(index_file, headers=SPA_NO_CACHE_HEADERS)
    return JSONResponse(
        content={
            "service": settings.PROJECT_NAME,
            "version": "1.0.0",
            "status": "OPERATIONAL",
            "admin_panel_url": "/admin",
            "docs_url": "/docs",
            "health_url": "/health/ready",
            "privacy_policy": "/privacy-policy",
            "api_v1_prefix": settings.API_V1_STR,
        },
        headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"},
    )

@app.get("/privacy-policy", response_class=HTMLResponse)
async def privacy_policy():
    """Google Play Store compliant public Privacy Policy."""
    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Privacy Policy - E-Rickshaw & E-Rickshaw Partner</title>
        <style>
            body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; line-height: 1.6; color: #2d3748; max-width: 820px; margin: 0 auto; padding: 24px; background-color: #f7fafc; }
            .container { background: #ffffff; padding: 40px; border-radius: 12px; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1); }
            h1 { color: #1a202c; border-bottom: 2px solid #22c55e; padding-bottom: 12px; }
            h2 { color: #15803d; margin-top: 28px; }
            .highlight { background-color: #dcfce7; padding: 12px; border-left: 4px solid #16a34a; border-radius: 4px; margin: 16px 0; }
            ul { padding-left: 20px; }
            li { margin-bottom: 8px; }
            footer { margin-top: 40px; font-size: 0.9em; color: #718096; text-align: center; }
        </style>
    </head>
    <body>
        <div class="container">
            <h1>Privacy Policy</h1>
            <p><strong>Effective Date:</strong> October 27, 2026</p>
            <p>This Privacy Policy applies to the <strong>E-Rickshaw</strong> (Customer) and <strong>E-Rickshaw Partner</strong> (Driver) mobile applications operated by E-Rickshaw Mobility Platform.</p>

            <h2>1. Information We Collect</h2>
            <ul>
                <li><strong>Personal Identifiers:</strong> Mobile telephone number, full name, email address (for booking confirmations and receipts).</li>
                <li><strong>Precise Location Data:</strong> Real-time GPS location (latitude, longitude, heading) collected to calculate pickup distance, navigation routes, and accurate affordable fares.</li>
                <li><strong>Device Information:</strong> Device model and operating system version for real-time ride tracking and in-app communications.</li>
                <li><strong>Payment Transaction Data:</strong> Payment transaction IDs and settlement statuses processed securely via certified payment gateways (Razorpay/UPI). We do not store raw card numbers.</li>
            </ul>

            <div class="highlight">
                <strong>Location Data Disclosure (Google Play Compliance):</strong><br>
                • <strong>Customer App:</strong> We access precise location while the app is active to locate nearby electric rickshaws and display pickup ETAs.<br>
                • <strong>Driver Partner App:</strong> We collect precise location data continuously—including when the app is running in the background via a persistent Foreground Service (<code>FOREGROUND_SERVICE_LOCATION</code>)—to enable accurate ride dispatch, passenger live telemetry, route navigation, and safety verification throughout the active duty period.
            </div>

            <h2>2. How We Use Your Information</h2>
            <ul>
                <li>To allocate and dispatch electric rickshaw rides matching customer pickup requests.</li>
                <li>To calculate transparent, affordable tariffs based on actual distance and elapsed travel time.</li>
                <li>To process digital payments and driver earnings settlements.</li>
                <li>To ensure passenger and driver safety through real-time telemetry and state verification.</li>
            </ul>

            <h2>3. Data Storage, Security & Cloud Providers</h2>
            <p>Your data is encrypted in transit using Transport Layer Security (TLS 1.3 / HTTPS) and stored in enterprise-grade secured cloud infrastructure with access controls, cryptographic tokens, and row-level security.</p>

            <h2>4. User Rights & Account Deletion Policy</h2>
            <p>You have full ownership of your data. You may request account deactivation and personal data deletion at any time by:</p>
            <ul>
                <li>Using the in-app <strong>"Delete Account"</strong> feature within your Profile settings.</li>
                <li>Submitting a formal request to our privacy team at <code>privacy@erickshaw.in</code>.</li>
            </ul>
            <p>Upon request, your personal credentials will be permanently anonymized and purged from active systems within 30 days.</p>

            <h2>5. Contact Us</h2>
            <p>If you have any questions regarding this policy, please reach out to our privacy compliance officer at:</p>
            <p><strong>Email:</strong> support@erickshaw.in | grievance@erickshaw.in<br>
            <strong>Operating Location:</strong> Mumbai, Maharashtra, India</p>

            <footer>
                &copy; 2026 E-Rickshaw Mobility Platform. All rights reserved.
            </footer>
        </div>
    </body>
    </html>
    """

@app.get("/{full_path:path}", include_in_schema=False)
async def catch_all_spa(full_path: str, request: Request):
    """Serve only known legacy SPA aliases; unknown paths must fail closed."""
    norm = full_path.strip("/")

    # Reject API and system routes with JSON 404
    if norm.startswith(("api/", "api", "health", "docs", "openapi.json", "redoc", "privacy-policy", "ws")):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    # The Admin SPA serves its CSS/JS from the dedicated /static mount.
    # Never translate arbitrary root-level URL paths into filesystem paths here.
    # This catch-all only serves the three documented browser aliases.
    spa_aliases = {"dashboard", "rides", "fleet"}
    is_known_spa_alias = any(
        norm == alias or norm.startswith(f"{alias}/")
        for alias in spa_aliases
    )
    accepts_html = "text/html" in request.headers.get("accept", "").lower()
    if is_known_spa_alias and accepts_html:
        index_file = os.path.join(STATIC_ADMIN_DIR, "index.html")
        if os.path.exists(index_file):
            return FileResponse(index_file, headers=SPA_NO_CACHE_HEADERS)

    return JSONResponse(
        status_code=404,
        content={"detail": "Not Found"},
        headers={"Cache-Control": "no-store"},
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=True)
