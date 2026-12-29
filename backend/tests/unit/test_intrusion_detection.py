import time
from unittest.mock import patch

import pytest
from starlette.requests import Request

from backend.infrastructure.security import intrusion_detection as ids


class FakeStrictRedis:
    def __init__(self):
        self.values = {}
        self.counts = {}

    async def get_strict(self, key):
        return self.values.get(key)

    async def incr_strict(self, key, ex=None):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    async def set_nx_strict(self, key, value, ex):
        if key in self.values:
            return False
        self.values[key] = value
        return True

    async def delete_strict(self, key):
        self.values.pop(key, None)
        return True


def make_request(path="/api/v1/auth/otp/verify"):
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"secret=must-not-be-logged",
        "headers": [(b"user-agent", b"ids-test")],
        "client": ("8.8.8.8", 12345),
        "server": ("api.example.test", 443),
    }
    return Request(scope)


@pytest.fixture
def ids_enabled(monkeypatch):
    redis = FakeStrictRedis()
    monkeypatch.setattr(ids, "redis_client", redis)
    monkeypatch.setattr(ids, "_enabled", lambda: True)
    monkeypatch.setattr(ids, "AUTH_FAILURE_THRESHOLD", 3)
    monkeypatch.setattr(ids, "ADMIN_DENIAL_THRESHOLD", 3)
    monkeypatch.setattr(ids, "PROBE_THRESHOLD", 2)
    monkeypatch.setattr(ids, "extract_client_ip", lambda request: "8.8.8.8")
    monkeypatch.setattr(ids.settings, "SECRET_KEY", "test-only-secret-key-material-32-bytes-minimum")
    return redis


@pytest.mark.asyncio
async def test_repeated_auth_failures_create_temporary_ip_block(ids_enabled):
    request = make_request()

    assert await ids.observe_security_response(request, 401) is False
    assert await ids.observe_security_response(request, 401) is False
    assert await ids.observe_security_response(request, 401) is True

    response = await ids.enforce_intrusion_block(request)
    assert response is not None
    assert response.status_code == 429
    assert 0 < int(response.headers["Retry-After"]) <= ids.BLOCK_SECONDS


@pytest.mark.asyncio
async def test_unrelated_403_does_not_count_or_block(ids_enabled):
    request = make_request("/api/v1/rides/current")
    assert await ids.observe_security_response(request, 403) is False
    assert ids_enabled.counts == {}


@pytest.mark.asyncio
async def test_repeated_sensitive_file_probes_are_detected(ids_enabled):
    request = make_request("/.env%2egit/config")
    assert await ids.observe_security_response(request, 404) is False
    assert await ids.observe_security_response(request, 404) is True
    assert await ids.enforce_intrusion_block(request) is not None


@pytest.mark.asyncio
async def test_non_global_source_ip_is_not_banned(monkeypatch, ids_enabled):
    request = make_request()
    monkeypatch.setattr(ids, "extract_client_ip", lambda request: "127.0.0.1")
    assert await ids.observe_security_response(request, 401) is False
    assert ids_enabled.counts == {}


@pytest.mark.asyncio
async def test_health_liveness_is_never_blocked(ids_enabled):
    request = make_request("/health/live")
    assert await ids.enforce_intrusion_block(request) is None


@pytest.mark.asyncio
async def test_malformed_block_key_is_removed(ids_enabled):
    request = make_request()
    block_key = f"security:ips:block:{ids._ip_digest('8.8.8.8')}"
    ids_enabled.values[block_key] = "not-a-timestamp"
    assert await ids.enforce_intrusion_block(request) is None
    assert block_key not in ids_enabled.values


@pytest.mark.asyncio
async def test_block_uses_expiring_timestamp():
    request = make_request()
    redis = FakeStrictRedis()
    digest = ids._ip_digest("8.8.8.8")
    redis.values[f"security:ips:block:{digest}"] = str(int(time.time()) + 60)
    with patch.object(ids, "redis_client", redis), patch.object(ids, "_enabled", return_value=True), patch.object(ids, "extract_client_ip", return_value="8.8.8.8"):
        response = await ids.enforce_intrusion_block(request)
    assert response is not None
    assert response.status_code == 429



@pytest.mark.asyncio
async def test_http_middleware_blocks_ip_before_auth_route(monkeypatch, ids_enabled):
    from httpx import ASGITransport, AsyncClient
    from backend.main import app

    monkeypatch.setattr(ids, "extract_client_ip", lambda request: "8.8.8.8")
    block_key = f"security:ips:block:{ids._ip_digest('8.8.8.8')}"
    ids_enabled.values[block_key] = str(int(time.time()) + 120)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://api.example.test") as client:
        response = await client.get("/api/v1/auth/otp/verify")

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) <= 120
    assert response.headers["Cache-Control"] == "no-store"

