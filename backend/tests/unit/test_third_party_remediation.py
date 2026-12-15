import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import HTTPException

from backend.infrastructure.cache.redis_client import _redact_redis_url, RedisManager
from backend.integrations.maps.provider import MapboxProvider
from backend.integrations.sms.provider import TwilioVerifyProvider, get_sms_provider
import backend.integrations.sms.provider as sms_mod


def test_redact_redis_url_masks_credentials():
    assert _redact_redis_url("redis://:supersecret@redis.example.com:6379/0") == "redis://***@redis.example.com:6379/0"
    assert _redact_redis_url("rediss://default:token123@upstash.io:6380") == "rediss://default:***@upstash.io:6380"
    assert _redact_redis_url("redis://localhost:6379/0") == "redis://localhost:6379/0"
    assert _redact_redis_url(None) == "<unset>"


@pytest.mark.asyncio
async def test_redis_acquire_lock_fails_closed_in_production():
    client = RedisManager()
    with patch.object(client, "_get_redis", new=AsyncMock(return_value=None)), \
         patch("backend.infrastructure.cache.redis_client.settings") as mock_settings:
        mock_settings.ENVIRONMENT = "production"
        acquired = await client.acquire_lock("ride:lock:1", "tok-1", timeout_seconds=5)
        assert acquired is False


@pytest.mark.asyncio
async def test_mapbox_validate_address_unconfigured_returns_unverified():
    provider = MapboxProvider(access_token="")
    res = await provider.validate_address("MG Road", "Bengaluru", "560001")
    assert res["valid"] is False
    assert res["verdict"] == "UNVERIFIED"


@pytest.mark.asyncio
async def test_twilio_error_does_not_leak_provider_message():
    provider = TwilioVerifyProvider(account_sid="AC123", auth_token="tok", verify_service_sid="VA123")
    mock_resp = MagicMock()
    mock_resp.status_code = 400
    mock_resp.json.return_value = {"code": 99999, "message": "Internal Twilio secret detail"}
    mock_resp.text = "Internal Twilio secret detail"

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=mock_resp)):
        with pytest.raises(HTTPException) as exc_info:
            await provider.send_verification_otp("+919876543210")
        assert "Internal Twilio secret detail" not in str(exc_info.value.detail)
        assert exc_info.value.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("http_status", "provider_code", "expected_status"),
    [
        (429, 60203, 429),
        (503, 20500, 502),
        (401, 20003, 502),
    ],
)
async def test_twilio_verify_check_surfaces_provider_failures_safely(http_status, provider_code, expected_status):
    provider = TwilioVerifyProvider(account_sid="AC123", auth_token="tok", verify_service_sid="VA123")
    mock_resp = MagicMock()
    mock_resp.status_code = http_status
    mock_resp.json.return_value = {"code": provider_code, "message": "Internal Twilio detail"}

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=mock_resp)):
        with pytest.raises(HTTPException) as exc_info:
            await provider.verify_otp("+919876543210", "123456")

    assert exc_info.value.status_code == expected_status
    assert "Internal Twilio detail" not in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_twilio_verify_check_invalid_code_is_not_a_provider_outage():
    provider = TwilioVerifyProvider(account_sid="AC123", auth_token="tok", verify_service_sid="VA123")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": "pending", "valid": False}

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=mock_resp)):
        assert await provider.verify_otp("+919876543210", "123456") is False


def test_sms_provider_factory_rejects_unsupported_provider():
    sms_mod._sms_provider_instance = None
    with patch.object(sms_mod.settings, "SMS_PROVIDER", "unsupported_sms"):
        with pytest.raises(ValueError, match="Unsupported SMS_PROVIDER"):
            get_sms_provider()
    sms_mod._sms_provider_instance = None


@pytest.mark.asyncio
async def test_twilio_send_includes_valid_sms_retriever_app_hash():
    provider = TwilioVerifyProvider(account_sid="AC123", auth_token="tok", verify_service_sid="VA123")
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"sid": "VE123", "status": "pending"}
    mock_client = MagicMock()
    mock_client.post = AsyncMock(return_value=mock_resp)

    with patch("backend.integrations.sms.provider.get_http_client", return_value=mock_client):
        result = await provider.send_verification_otp(
            "+919876543210",
            app_hash="Abcdefghijk",
        )

    assert result["success"] is True
    request_kwargs = mock_client.post.await_args.kwargs
    assert request_kwargs["data"]["AppHash"] == "Abcdefghijk"
    assert request_kwargs["data"]["Channel"] == "sms"


@pytest.mark.asyncio
async def test_twilio_send_rejects_malformed_sms_retriever_app_hash():
    provider = TwilioVerifyProvider(account_sid="AC123", auth_token="tok", verify_service_sid="VA123")
    with pytest.raises(HTTPException) as exc_info:
        await provider.send_verification_otp("+919876543210", app_hash="not-an-app-hash")
    assert exc_info.value.status_code == 400
