import json
import logging

from starlette.requests import Request

from backend.infrastructure.security.security_events import emit_security_event


def _request(path="/api/v1/admin/users"):
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"access_token=must-not-be-logged",
        "headers": [
            (b"user-agent", b"security-test-agent"),
            (b"authorization", b"Bearer never-log-this-token"),
        ],
        "client": ("203.0.113.10", 43120),
        "server": ("api.example.test", 443),
    }
    request = Request(scope)
    request.state.correlation_id = "corr-security-test"
    return request


def test_security_event_is_structured_and_excludes_secrets(caplog):
    request = _request()

    with caplog.at_level(logging.WARNING, logger="security.events"):
        event = emit_security_event(
            request,
            event_type="authorization_denied",
            status_code=403,
        )

    assert event["event"] == "security_event"
    assert event["event_type"] == "authorization_denied"
    assert event["status_code"] == 403
    assert event["client_ip"] == "203.0.113.10"
    assert event["correlation_id"] == "corr-security-test"

    log_line = next(record.message for record in caplog.records if "SECURITY_EVENT" in record.message)
    payload = json.loads(log_line.split("SECURITY_EVENT ", 1)[1])
    assert payload["path"] == "/api/v1/admin/users"
    assert "access_token" not in log_line
    assert "never-log-this-token" not in log_line
    assert "Bearer" not in log_line



import pytest
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
async def test_sensitive_path_probe_is_logged_without_query_data(caplog):
    from backend.main import app

    with caplog.at_level(logging.WARNING, logger="security.events"):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/.env?token=must-not-appear")

    assert response.status_code == 404
    assert response.headers.get("cache-control") == "no-store"
    log_line = next(record.message for record in caplog.records if "SECURITY_EVENT" in record.message)
    assert "sensitive_path_probe" in log_line
    assert "must-not-appear" not in log_line
    assert "token=" not in log_line


@pytest.mark.asyncio
async def test_unauthorized_api_access_emits_security_event(caplog):
    from backend.main import app

    with caplog.at_level(logging.WARNING, logger="security.events"):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/health/metrics")

    assert response.status_code in (401, 403)
    log_line = next(record.message for record in caplog.records if "SECURITY_EVENT" in record.message)
    payload = json.loads(log_line.split("SECURITY_EVENT ", 1)[1])
    assert payload["event"] == "security_event"
    assert payload["event_type"] in {"authentication_failure", "authorization_denied"}
    assert payload["status_code"] == response.status_code
    assert payload["path"] == "/health/metrics"
