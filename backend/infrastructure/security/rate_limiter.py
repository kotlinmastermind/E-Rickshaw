import hashlib
import ipaddress
import logging
import os
import time
from typing import Dict, Optional
from fastapi import Request, HTTPException, status
from backend.infrastructure.cache.redis_client import redis_client
from backend.integrations.sms.provider import normalize_e164_phone
from backend.infrastructure.security.edge_auth import edge_auth_required, is_trusted_edge_request

logger = logging.getLogger("security.rate_limit")
_last_rate_limit_warning_by_scope: dict[str, float] = {}


def _warn_rate_limit_unavailable(scope: str) -> None:
    """Throttle outage warnings so a Redis incident cannot amplify log volume."""
    now = time.monotonic()
    previous = _last_rate_limit_warning_by_scope.get(scope, 0.0)
    if now - previous >= 60.0:
        _last_rate_limit_warning_by_scope[scope] = now
        logger.warning("SECURITY_RATE_LIMIT_UNAVAILABLE scope=%s", scope)


# Cloudflare's published proxied-traffic source ranges. Keep this list aligned
# with https://www.cloudflare.com/ips/; custom deployments may override it with
# an explicit comma-separated TRUSTED_PROXY_IPS list.
_CLOUDFLARE_PROXY_CIDRS = (
    "103.21.244.0/22",
    "103.22.200.0/22",
    "103.31.4.0/22",
    "104.16.0.0/13",
    "104.24.0.0/14",
    "108.162.192.0/18",
    "131.0.72.0/22",
    "141.101.64.0/18",
    "162.158.0.0/15",
    "172.64.0.0/13",
    "173.245.48.0/20",
    "188.114.96.0/20",
    "190.93.240.0/20",
    "197.234.240.0/22",
    "198.41.128.0/17",
    "2400:cb00::/32",
    "2405:8100::/32",
    "2405:b500::/32",
    "2606:4700::/32",
    "2803:f800::/32",
    "2a06:98c0::/29",
    "2c0f:f248::/32",
)


def _parse_trusted_proxies() -> list[ipaddress._BaseNetwork]:
    raw = os.getenv("TRUSTED_PROXY_IPS", "").strip()
    candidates = raw.split(",") if raw else _CLOUDFLARE_PROXY_CIDRS
    networks = []
    for item in candidates:
        candidate = item.strip()
        if not candidate:
            continue
        try:
            networks.append(ipaddress.ip_network(candidate, strict=False))
        except ValueError:
            continue
    return networks


def _is_trusted_proxy_ip(ip_str: str) -> bool:
    # Never treat a wildcard as proof that a request came from a trusted proxy.
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    for net in _parse_trusted_proxies():
        if addr in net:
            return True
    if os.getenv("TRUST_PROXY_HEADERS", "").strip().lower() in ("1", "true", "yes"):
        return addr.is_private or addr.is_loopback
    return False


def extract_client_ip(request: Request) -> str:
    """
    Determines client IP safely, honoring X-Forwarded-For only when the direct
    peer is a configured trusted proxy and extracting the rightmost untrusted valid IP.
    """
    client = getattr(request, "client", None)
    direct_ip = getattr(client, "host", None) or "127.0.0.1"
    headers = getattr(request, "headers", None) or {}
    # On Render, the immediate TCP peer can be Render's own ingress proxy rather
    # than a Cloudflare edge address. In production, a valid Cloudflare-injected
    # origin secret is stronger proof of provenance than the peer IP alone.
    if edge_auth_required() and is_trusted_edge_request(headers):
        cf_connecting_ip = headers.get("cf-connecting-ip") or headers.get("CF-Connecting-IP")
        if cf_connecting_ip:
            try:
                return str(ipaddress.ip_address(cf_connecting_ip.strip()))
            except ValueError:
                pass

    if _is_trusted_proxy_ip(direct_ip):
        # Cloudflare overwrites CF-Connecting-IP at its edge. Trust it only when
        # the TCP peer itself belongs to a published Cloudflare proxy range.
        cf_connecting_ip = headers.get("cf-connecting-ip") or headers.get("CF-Connecting-IP")
        if cf_connecting_ip:
            try:
                return str(ipaddress.ip_address(cf_connecting_ip.strip()))
            except ValueError:
                pass

    forwarded_for = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
    if forwarded_for and _is_trusted_proxy_ip(direct_ip):
        parts = [p.strip() for p in forwarded_for.split(",") if p.strip()]
        for candidate in reversed(parts):
            try:
                ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if not _is_trusted_proxy_ip(candidate):
                return candidate
        for candidate in parts:
            try:
                ipaddress.ip_address(candidate)
                return candidate
            except ValueError:
                continue
    return direct_ip


async def _enforce_rate_limit(
    identifier: str,
    scope: str,
    max_requests: int,
    window_seconds: int,
    fail_closed: bool = False,
) -> Dict[str, str]:
    now = int(time.time())
    window_bucket = now // window_seconds
    cache_key = f"ratelimit:{scope}:{identifier}:{window_bucket}"

    try:
        if fail_closed:
            # Authentication/OTP counters must be shared across all API instances.
            # RedisManager.incr_strict never falls back to process-local memory.
            current_count = await redis_client.incr_strict(
                cache_key,
                ex=window_seconds * 2,
            )
        else:
            current_count = await redis_client.incr(cache_key, ex=window_seconds * 2)
    except Exception:
        if not fail_closed:
            raise
        _warn_rate_limit_unavailable(scope)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication rate limiting is temporarily unavailable. Please retry shortly.",
            headers={
                "Retry-After": "5",
                "Cache-Control": "no-store",
            },
        ) from None

    remaining = max(0, max_requests - current_count)
    reset_time = (window_bucket + 1) * window_seconds
    retry_after = max(1, reset_time - now)

    headers = {
        "X-RateLimit-Limit": str(max_requests),
        "X-RateLimit-Remaining": str(remaining),
        "X-RateLimit-Reset": str(reset_time),
    }

    if current_count > max_requests:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded for {scope}. Please retry in {retry_after} seconds.",
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(max_requests),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset_time),
            },
        )
    return headers


class RateLimiter:
    """
    Production-grade distributed rate limiter supporting sliding-window / token counters
    backed by Redis with seamless local fallback. Returns standard 429 Too Many Requests
    with Retry-After and X-RateLimit headers.
    """
    def __init__(
        self,
        max_requests: int,
        window_seconds: int = 60,
        scope: str = "global",
        by_user: bool = False,
        fail_closed: bool = False,
    ):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.scope = scope
        self.by_user = by_user
        self.fail_closed = fail_closed

    async def __call__(self, request: Request):
        client_ip = extract_client_ip(request)
        user_id = None
        if self.by_user:
            user = getattr(request.state, "user", None)
            if user:
                user_id = getattr(user, "id", None)

        identifier = f"user:{user_id}" if user_id else f"ip:{client_ip}"
        request.state.rate_limit_headers = await _enforce_rate_limit(
            identifier=identifier,
            scope=self.scope,
            max_requests=self.max_requests,
            window_seconds=self.window_seconds,
            fail_closed=self.fail_closed,
        )
        return True


async def enforce_phone_rate_limit(
    phone_number: str,
    scope: str = "otp_phone",
    max_requests: int = 5,
    window_seconds: int = 300,
    fail_closed: bool = False,
) -> bool:
    """Enforces a per-normalized-phone rate limit independent of client IP."""
    norm_phone = normalize_e164_phone(phone_number)
    if not norm_phone:
        return True
    phone_hash = hashlib.sha256(norm_phone.encode("utf-8")).hexdigest()[:32]
    await _enforce_rate_limit(
        identifier=f"phone:{phone_hash}",
        scope=scope,
        max_requests=max_requests,
        window_seconds=window_seconds,
        fail_closed=fail_closed,
    )
    return True


# Configurable rate limits with environment overrides (elevated during test runs)
AUTH_LIMIT = int(os.getenv("RATE_LIMIT_AUTH", "1000" if os.getenv("TESTING") == "1" else "60"))
OTP_PHONE_REQUEST_LIMIT = int(os.getenv("RATE_LIMIT_OTP_PHONE", "5"))
OTP_PHONE_VERIFY_LIMIT = int(os.getenv("RATE_LIMIT_OTP_VERIFY_PHONE", "10"))
RIDE_LIMIT = int(os.getenv("RATE_LIMIT_RIDE", "30"))
DRIVER_LIMIT = int(os.getenv("RATE_LIMIT_DRIVER", "60"))
PAYMENT_LIMIT = int(os.getenv("RATE_LIMIT_PAYMENT", "30"))
CHAT_LIMIT = int(os.getenv("RATE_LIMIT_CHAT", "100"))
ADMIN_LIMIT = int(os.getenv("RATE_LIMIT_ADMIN", "100"))
DEVICE_TOKEN_LIMIT = int(os.getenv("RATE_LIMIT_DEVICE_TOKEN", "30"))
SESSION_REVOCATION_LIMIT = int(os.getenv("RATE_LIMIT_SESSION_REVOCATION", "20"))

# Predefined rate limiters for key endpoints
auth_rate_limiter = RateLimiter(
    max_requests=AUTH_LIMIT,
    window_seconds=60,
    scope="auth",
    fail_closed=True,
)
otp_rate_limiter = RateLimiter(
    max_requests=10,
    window_seconds=60,
    scope="otp_request",
    fail_closed=True,
)
ride_booking_rate_limiter = RateLimiter(max_requests=RIDE_LIMIT, window_seconds=60, scope="ride_booking", by_user=True)
driver_accept_rate_limiter = RateLimiter(max_requests=DRIVER_LIMIT, window_seconds=60, scope="driver_accept", by_user=True)
payment_rate_limiter = RateLimiter(max_requests=PAYMENT_LIMIT, window_seconds=60, scope="payment", by_user=True)
chat_rate_limiter = RateLimiter(max_requests=CHAT_LIMIT, window_seconds=60, scope="chat", by_user=True)
admin_bulk_rate_limiter = RateLimiter(max_requests=ADMIN_LIMIT, window_seconds=60, scope="admin_bulk", by_user=True)
session_revocation_rate_limiter = RateLimiter(
    max_requests=SESSION_REVOCATION_LIMIT,
    window_seconds=60,
    scope="session_revocation",
    fail_closed=False,
)
device_token_rate_limiter = RateLimiter(max_requests=DEVICE_TOKEN_LIMIT, window_seconds=60, scope="device_token", by_user=True)
