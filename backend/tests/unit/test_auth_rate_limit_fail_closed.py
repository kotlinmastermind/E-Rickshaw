import pytest
from fastapi import HTTPException

from backend.infrastructure.security import rate_limiter


class FakeRedis:
    def __init__(self, *, strict_result=1, strict_error=None):
        self.strict_result = strict_result
        self.strict_error = strict_error
        self.strict_calls = []
        self.fallback_calls = []

    async def incr_strict(self, key, ex=None):
        self.strict_calls.append((key, ex))
        if self.strict_error:
            raise self.strict_error
        return self.strict_result

    async def incr(self, key, ex=None):
        self.fallback_calls.append((key, ex))
        return 1


@pytest.mark.asyncio
async def test_auth_rate_limit_uses_strict_shared_redis_counter(monkeypatch):
    monkeypatch.setattr(rate_limiter.time, "time", lambda: 30)
    fake = FakeRedis(strict_result=3)
    monkeypatch.setattr(rate_limiter, "redis_client", fake)

    headers = await rate_limiter._enforce_rate_limit(
        identifier="ip:203.0.113.10",
        scope="auth",
        max_requests=10,
        window_seconds=60,
        fail_closed=True,
    )

    assert fake.strict_calls == [("ratelimit:auth:ip:203.0.113.10:0", 120)]
    assert fake.fallback_calls == []
    assert headers["X-RateLimit-Remaining"] == "7"


@pytest.mark.asyncio
async def test_auth_rate_limit_returns_503_when_strict_redis_unavailable(monkeypatch):
    monkeypatch.setattr(rate_limiter.time, "time", lambda: 30)
    fake = FakeRedis(strict_error=ConnectionError("redis unavailable"))
    monkeypatch.setattr(rate_limiter, "redis_client", fake)

    with pytest.raises(HTTPException) as error:
        await rate_limiter._enforce_rate_limit(
            identifier="ip:203.0.113.10",
            scope="auth",
            max_requests=10,
            window_seconds=60,
            fail_closed=True,
        )

    assert error.value.status_code == 503
    assert error.value.headers["Retry-After"] == "5"
    assert error.value.headers["Cache-Control"] == "no-store"
    assert "redis unavailable" not in error.value.detail
    assert fake.fallback_calls == []


@pytest.mark.asyncio
async def test_phone_otp_rate_limit_uses_strict_counter(monkeypatch):
    monkeypatch.setattr(rate_limiter.time, "time", lambda: 30)
    fake = FakeRedis(strict_result=2)
    monkeypatch.setattr(rate_limiter, "redis_client", fake)

    await rate_limiter.enforce_phone_rate_limit(
        "+919876543210",
        scope="otp_request_phone",
        max_requests=5,
        window_seconds=300,
        fail_closed=True,
    )

    assert len(fake.strict_calls) == 1
    assert fake.strict_calls[0][0].startswith("ratelimit:otp_request_phone:phone:")
    assert fake.strict_calls[0][1] == 600
    assert fake.fallback_calls == []


@pytest.mark.asyncio
async def test_phone_otp_rate_limit_returns_503_when_redis_unavailable(monkeypatch):
    monkeypatch.setattr(rate_limiter.time, "time", lambda: 30)
    fake = FakeRedis(strict_error=ConnectionError("redis unavailable"))
    monkeypatch.setattr(rate_limiter, "redis_client", fake)

    with pytest.raises(HTTPException) as error:
        await rate_limiter.enforce_phone_rate_limit(
            "+919876543210",
            scope="otp_verify_phone",
            max_requests=10,
            window_seconds=60,
            fail_closed=True,
        )

    assert error.value.status_code == 503
    assert fake.fallback_calls == []


@pytest.mark.asyncio
async def test_non_auth_rate_limit_keeps_existing_memory_fallback(monkeypatch):
    monkeypatch.setattr(rate_limiter.time, "time", lambda: 30)
    fake = FakeRedis()
    monkeypatch.setattr(rate_limiter, "redis_client", fake)

    await rate_limiter._enforce_rate_limit(
        identifier="user:ride-1",
        scope="ride_booking",
        max_requests=30,
        window_seconds=60,
        fail_closed=False,
    )

    assert fake.fallback_calls == [("ratelimit:ride_booking:user:ride-1:0", 120)]
    assert fake.strict_calls == []


def test_auth_and_otp_limiters_are_fail_closed():
    assert rate_limiter.auth_rate_limiter.fail_closed is True
    assert rate_limiter.otp_rate_limiter.fail_closed is True


@pytest.mark.parametrize(
    "route_path",
    [
        "/auth/passkey/login-challenge",
        "/auth/email/send-verification",
        "/auth/email/verify",
    ],
)
def test_sensitive_auth_routes_attach_shared_fail_closed_limiter(route_path):
    from backend.api.routes import auth as auth_routes

    route = next(
        route
        for route in auth_routes.router.routes
        if getattr(route, "path", None) == route_path
    )
    assert any(
        getattr(dependency, "dependency", None) is rate_limiter.auth_rate_limiter
        for dependency in route.dependencies
    )


@pytest.mark.parametrize("route_path", ["/auth/logout", "/auth/logout-all"])
def test_session_revocation_routes_do_not_depend_on_redis_availability(route_path):
    from backend.api.routes import auth as auth_routes

    route = next(
        route
        for route in auth_routes.router.routes
        if getattr(route, "path", None) == route_path
    )
    dependencies = [
        getattr(dependency, "dependency", None)
        for dependency in route.dependencies
    ]
    assert rate_limiter.session_revocation_rate_limiter.fail_closed is False
    assert rate_limiter.session_revocation_rate_limiter in dependencies
    assert rate_limiter.auth_rate_limiter not in dependencies
