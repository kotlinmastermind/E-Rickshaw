from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
import time
from urllib.parse import unquote

from fastapi import Request
from fastapi.responses import JSONResponse

from backend.core.config import settings
from backend.infrastructure.cache.redis_client import redis_client
from backend.infrastructure.security.rate_limiter import extract_client_ip

logger = logging.getLogger("security.intrusion")
_last_unavailable_warning_at = 0.0


def _warn_unavailable(operation: str) -> None:
    """Throttle degraded-state logging so a Redis outage cannot flood Production logs."""
    global _last_unavailable_warning_at
    now = time.monotonic()
    if now - _last_unavailable_warning_at >= 60.0:
        _last_unavailable_warning_at = now
        logger.warning("SECURITY_IDS_UNAVAILABLE operation=%s", operation)


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return min(maximum, max(minimum, value))


WINDOW_SECONDS = _bounded_int("SECURITY_IDS_WINDOW_SECONDS", 300, 60, 3600)
BLOCK_SECONDS = _bounded_int("SECURITY_IP_BLOCK_SECONDS", 900, 60, 3600)
AUTH_FAILURE_THRESHOLD = _bounded_int("SECURITY_IDS_AUTH_THRESHOLD", 30, 10, 500)
ADMIN_DENIAL_THRESHOLD = _bounded_int("SECURITY_IDS_ADMIN_THRESHOLD", 20, 5, 250)
PROBE_THRESHOLD = _bounded_int("SECURITY_IDS_PROBE_THRESHOLD", 8, 3, 100)

AUTH_PREFIXES = ("/api/v1/auth",)
SENSITIVE_PREFIXES = (
    "/api/v1/admin",
    "/api/v1/customer/kyc",
    "/api/v1/driver/documents",
    "/api/v1/driver/inspection",
)
SENSITIVE_COMPONENTS = frozenset({
    ".git", ".hg", ".svn", ".bzr", ".env", ".ssh", ".aws",
    ".htaccess", ".htpasswd", "wp-admin", "wp-login.php",
    "xmlrpc.php", "phpmyadmin", "actuator", "server-status",
})
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")


def _enabled() -> bool:
    if os.getenv("TESTING") == "1":
        return False
    default = "true" if settings.ENVIRONMENT in {"production", "staging"} else "false"
    return os.getenv("SECURITY_IDS_ENABLED", default).strip().lower() in {"1", "true", "yes", "on"}


def _client_ip(request: Request) -> str | None:
    try:
        parsed = ipaddress.ip_address(extract_client_ip(request))
    except (TypeError, ValueError):
        return None
    # A shared private/internal or documentation address must never create a global block.
    return str(parsed) if parsed.is_global else None


def _ip_digest(client_ip: str) -> str:
    # A keyed digest avoids storing a trivially reversible plain-IP hash in Redis.
    key = str(settings.SECRET_KEY or "").encode("utf-8")
    if len(key) < 32:
        raise RuntimeError("SECURITY_IDS requires a strong application secret for IP-key derivation.")
    return hmac.new(key, client_ip.encode("ascii"), hashlib.sha256).hexdigest()[:32]


def _is_sensitive_probe(path: str) -> bool:
    decoded = path or ""
    for _ in range(2):
        next_value = unquote(decoded)
        if next_value == decoded:
            break
        decoded = next_value
    components = [part.casefold() for part in decoded.replace("\\", "/").split("/") if part]
    for component in components:
        if (
            component in SENSITIVE_COMPONENTS
            or component.endswith(SENSITIVE_SUFFIXES)
            or component.endswith((".bak", ".old", ".orig", "~"))
            or component.startswith(".env.")
        ):
            return True
    return False


def _failure_policy(request: Request, status_code: int) -> tuple[str, int] | None:
    path = (request.url.path or "/").casefold()
    if status_code == 404 and _is_sensitive_probe(path):
        return "sensitive_path_probe", PROBE_THRESHOLD
    if status_code == 401 and any(path == prefix or path.startswith(prefix + "/") for prefix in AUTH_PREFIXES):
        return "authentication_failure", AUTH_FAILURE_THRESHOLD
    if status_code == 403 and any(path == prefix or path.startswith(prefix + "/") for prefix in SENSITIVE_PREFIXES):
        return "authorization_denied", ADMIN_DENIAL_THRESHOLD
    return None


async def enforce_intrusion_block(request: Request) -> JSONResponse | None:
    """Reject requests from public IPs temporarily blocked by Redis-backed IPS.

    Security state is Redis-only: this never trusts per-process cache fallback.
    If Redis is unavailable, requests continue and an operational warning is emitted;
    this preserves service availability but means the IPS is temporarily degraded.
    """
    if not _enabled() or request.url.path == "/health/live":
        return None
    client_ip = _client_ip(request)
    if not client_ip:
        return None
    try:
        key = f"security:ips:block:{_ip_digest(client_ip)}"
        blocked_until = await redis_client.get_strict(key)
    except Exception:
        _warn_unavailable("block_lookup")
        return None
    if not blocked_until:
        return None
    try:
        retry_after = max(1, int(blocked_until) - int(time.time()))
    except (TypeError, ValueError):
        try:
            await redis_client.delete_strict(key)
        except Exception:
            _warn_unavailable("invalid_block_cleanup")
        return None
    return JSONResponse(
        status_code=429,
        content={"detail": "Temporary security block. Please retry later."},
        headers={
            "Retry-After": str(retry_after),
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
        },
    )


async def observe_security_response(request: Request, status_code: int) -> bool:
    """Detect repeated sensitive failures and create one expiring IP block.

    Only narrow endpoint/path classes and public client IPs are counted. Ordinary
    403/404 responses and 429 rate limits do not contribute to an automatic ban.
    """
    if not _enabled():
        return False
    policy = _failure_policy(request, int(status_code))
    if not policy:
        return False
    client_ip = _client_ip(request)
    if not client_ip:
        return False

    event_type, threshold = policy
    try:
        digest = _ip_digest(client_ip)
        counter_key = f"security:ids:fail:{event_type}:{digest}"
        block_key = f"security:ips:block:{digest}"
        count = await redis_client.incr_strict(counter_key, ex=WINDOW_SECONDS)
        if count < threshold:
            return False
        blocked_until = int(time.time()) + BLOCK_SECONDS
        created = await redis_client.set_nx_strict(
            block_key,
            str(blocked_until),
            ex=BLOCK_SECONDS,
        )
        if not created:
            return False
    except Exception:
        _warn_unavailable("observe_failure")
        return False

    try:
        from backend.infrastructure.security.security_events import emit_security_event
        emit_security_event(
            request,
            event_type="intrusion_detected",
            status_code=int(status_code),
            severity="high",
        )
        emit_security_event(
            request,
            event_type="ip_auto_blocked",
            status_code=429,
            severity="high",
        )
    except Exception:
        logger.exception("Failed to emit intrusion-response security events")
    logger.warning(
        "SECURITY_IP_BLOCK_CREATED category=%s threshold=%s window_seconds=%s block_seconds=%s",
        event_type,
        threshold,
        WINDOW_SECONDS,
        BLOCK_SECONDS,
    )
    return True

