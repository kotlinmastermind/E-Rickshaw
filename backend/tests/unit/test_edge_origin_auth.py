import pytest
from starlette.requests import Request
from httpx import ASGITransport, AsyncClient

from backend.core.config import settings
from backend.infrastructure.security.edge_auth import is_trusted_edge_request


def test_edge_auth_is_disabled_by_default(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", False)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", None)
    assert is_trusted_edge_request({})


def test_edge_auth_requires_exact_shared_secret(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", True)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", "a" * 96)
    assert is_trusted_edge_request({"x-vaisentra-origin-auth": "a" * 96})
    assert not is_trusted_edge_request({})
    assert not is_trusted_edge_request({"x-vaisentra-origin-auth": "b" * 96})
    assert not is_trusted_edge_request({"x-vaisentra-origin-auth": "a" * 95})


def test_edge_auth_only_enforces_production(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", True)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", "a" * 96)
    assert is_trusted_edge_request({})


@pytest.mark.asyncio
async def test_production_origin_rejects_direct_http_but_keeps_health_check(monkeypatch):
    from backend.main import app

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", True)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", "a" * 96)

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        blocked = await client.get("/api/v1/location/config")
        allowed = await client.get("/health/live")
        edge = await client.get(
            "/api/v1/location/config",
            headers={"X-Vaisentra-Origin-Auth": "a" * 96},
        )

    assert blocked.status_code == 403
    assert blocked.headers.get("cache-control") == "no-store"
    assert allowed.status_code == 200
    assert edge.status_code != 403


@pytest.mark.asyncio
async def test_websocket_handshake_rejects_direct_origin(monkeypatch, caplog):
    import logging
    from types import SimpleNamespace
    from backend.api.routes.ws import _reject_untrusted_edge

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", True)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", "d" * 96)

    class FakeWebSocket:
        headers = {}
        url = SimpleNamespace(path="/api/v1/ws/driver/dispatch")
        close_code = None

        async def close(self, *, code):
            self.close_code = code

    websocket = FakeWebSocket()
    websocket.url.path = "/ws/" + ("x" * 200) + "\r\nFORGED security event"
    with caplog.at_level(logging.WARNING, logger="backend.ws"):
        rejected = await _reject_untrusted_edge(websocket)
    assert rejected is True
    assert websocket.close_code == 1008
    assert "FORGED security event" not in caplog.text
    assert "path=" not in caplog.text


@pytest.mark.asyncio
async def test_websocket_handshake_accepts_valid_edge_token(monkeypatch):
    from types import SimpleNamespace
    from backend.api.routes.ws import _reject_untrusted_edge

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "REQUIRE_EDGE_ORIGIN_AUTH", True)
    monkeypatch.setattr(settings, "EDGE_ORIGIN_AUTH_TOKEN", "d" * 96)

    class FakeWebSocket:
        headers = {"x-vaisentra-origin-auth": "d" * 96}
        url = SimpleNamespace(path="/api/v1/ws/driver/dispatch")

        async def close(self, *, code):
            raise AssertionError("valid origin token must not close the websocket")

    assert await _reject_untrusted_edge(FakeWebSocket()) is False


def test_retired_render_api_origin_is_not_cors_allowed():
    assert "https://e-rickshaw-z32z.onrender.com" not in settings.BACKEND_CORS_ORIGINS
    assert "https://e-rickshaw-qa-api-5gdv.onrender.com" not in settings.BACKEND_CORS_ORIGINS
