import asyncio
import hashlib
from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient
import pytest
from fastapi import HTTPException

from backend.application.services import auth_service
from backend.application.services.auth_service import AuthService
from backend.infrastructure.cache.redis_client import RedisManager, redis_client
from backend.infrastructure.security.lockout import normalize_auth_identifier
from backend.integrations.sms.provider import normalize_e164_phone
from backend.main import app


@pytest.mark.asyncio
async def test_strict_nx_reservation_is_atomic_with_local_test_store(monkeypatch):
    monkeypatch.setenv("TESTING", "1")
    manager = RedisManager()
    manager.redis_url = None  # Exercise one shared in-process fallback, not a mixed Redis/fallback race.
    results = await asyncio.gather(
        *(manager.set_nx_strict("otp_cooldown:test", "1", ex=60) for _ in range(20))
    )
    assert sum(results) == 1


@pytest.mark.asyncio
async def test_otp_request_rejects_duplicate_reservation(monkeypatch):
    monkeypatch.setattr(auth_service.redis_client, "set_nx_strict", AsyncMock(return_value=False))
    provider = AsyncMock()
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    with pytest.raises(HTTPException) as exc:
        await AuthService(db=None).request_otp("+919876543210")

    assert exc.value.status_code == 429
    provider.send_verification_otp.assert_not_awaited()


@pytest.mark.asyncio
async def test_otp_request_fails_closed_when_redis_is_unavailable(monkeypatch):
    monkeypatch.setattr(
        auth_service.redis_client,
        "set_nx_strict",
        AsyncMock(side_effect=ConnectionError("redis unavailable")),
    )
    provider = AsyncMock()
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    with pytest.raises(HTTPException) as exc:
        await AuthService(db=None).request_otp("+919876543210")

    assert exc.value.status_code == 503
    provider.send_verification_otp.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_provider_failure_retains_cooldown_to_prevent_duplicate_sms(monkeypatch):
    monkeypatch.setattr(auth_service.redis_client, "set_nx_strict", AsyncMock(return_value=True))
    release = AsyncMock(return_value=True)
    monkeypatch.setattr(auth_service.redis_client, "delete_strict", release)
    provider = AsyncMock()
    provider.send_verification_otp.side_effect = RuntimeError("connection outcome unknown")
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    with pytest.raises(RuntimeError, match="connection outcome unknown"):
        await AuthService(db=None).request_otp("+919876543210")

    release.assert_not_awaited()


@pytest.mark.asyncio
async def test_definitive_provider_rejection_releases_reserved_cooldown(monkeypatch):
    monkeypatch.setattr(auth_service.redis_client, "set_nx_strict", AsyncMock(return_value=True))
    release = AsyncMock(return_value=True)
    monkeypatch.setattr(auth_service.redis_client, "delete_strict", release)
    provider = AsyncMock()
    provider.send_verification_otp.side_effect = HTTPException(status_code=400, detail="Invalid phone number")
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    with pytest.raises(HTTPException) as exc:
        await AuthService(db=None).request_otp("+919876543210")

    assert exc.value.status_code == 400
    release.assert_awaited_once_with(f"otp_cooldown:{hashlib.sha256('+919876543210'.encode('utf-8')).hexdigest()}")



@pytest.mark.asyncio
async def test_otp_send_does_not_claim_provider_expiry_from_local_settings(monkeypatch):
    monkeypatch.setattr(auth_service.redis_client, "set_nx_strict", AsyncMock(return_value=True))
    provider = AsyncMock()
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    result = await AuthService(db=None).request_otp("+919876543210")

    assert result["phone_masked"].endswith("3210")
    assert "expires_in_seconds" not in result
    assert result["resend_cooldown_seconds"] == auth_service.settings.OTP_RESEND_COOLDOWN_SECONDS
    provider.send_verification_otp.assert_awaited_once_with("+919876543210")


@pytest.mark.asyncio
async def test_otp_429_resend_returns_remaining_ttl_retry_after_header(monkeypatch):
    monkeypatch.setattr(auth_service.redis_client, "set_nx_strict", AsyncMock(return_value=False))
    monkeypatch.setattr(auth_service.redis_client, "ttl", AsyncMock(return_value=42))
    provider = AsyncMock()
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    with pytest.raises(HTTPException) as exc:
        await AuthService(db=None).request_otp("+919876543210")

    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"] == "42"
    assert "42" in exc.value.detail
    provider.send_verification_otp.assert_not_awaited()


@pytest.mark.asyncio
async def test_otp_request_idempotency_key_prevents_duplicate_sms(db_session, monkeypatch):
    provider = AsyncMock()
    provider.send_verification_otp = AsyncMock(return_value={"success": True, "status": "pending"})
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        headers = {"Idempotency-Key": "otp-idem-abc-123"}
        r1 = await ac.post("/api/v1/auth/otp/request", json={"phone_number": "+919876500001"}, headers=headers)
        assert r1.status_code == 200, r1.text
        assert r1.json()["resend_cooldown_seconds"] == auth_service.settings.OTP_RESEND_COOLDOWN_SECONDS

        r2 = await ac.post("/api/v1/auth/otp/request", json={"phone_number": "+919876500001"}, headers=headers)
        assert r2.status_code == 200, r2.text
        assert r2.json() == r1.json()

    provider.send_verification_otp.assert_awaited_once_with("+919876500001")


@pytest.mark.asyncio
async def test_otp_verify_five_failures_trigger_429_lockout(db_session, monkeypatch):
    provider = AsyncMock()
    provider.verify_otp = AsyncMock(return_value=False)
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    phone = "+919876500002"
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        for _ in range(4):
            res = await ac.post("/api/v1/auth/otp/verify", json={"phone_number": phone, "otp_code": "000000"})
            assert res.status_code == 401

        locked_res = await ac.post("/api/v1/auth/otp/verify", json={"phone_number": phone, "otp_code": "000000"})
        assert locked_res.status_code == 429
        assert "Retry-After" in locked_res.headers

        # Even a subsequent valid OTP must remain blocked by lockout
        provider.verify_otp = AsyncMock(return_value=True)
        blocked_res = await ac.post("/api/v1/auth/otp/verify", json={"phone_number": phone, "otp_code": "123456"})
        assert blocked_res.status_code == 429


@pytest.mark.asyncio
async def test_otp_per_phone_rate_limit_and_trunk_normalization(db_session, monkeypatch):
    assert normalize_e164_phone("09876543210") == "+919876543210"
    assert normalize_e164_phone("+19876543210") == "+19876543210"
    assert normalize_e164_phone("+447911123456") == "+447911123456"
    assert normalize_auth_identifier("+19876543210") != normalize_auth_identifier("+919876543210")

    import backend.api.routes.auth as auth_routes
    monkeypatch.setattr(auth_routes, "OTP_PHONE_REQUEST_LIMIT", 2)
    monkeypatch.setattr(auth_service.redis_client, "set_nx_strict", AsyncMock(return_value=True))
    provider = AsyncMock()
    provider.send_verification_otp = AsyncMock(return_value={"success": True, "status": "pending"})
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        r1 = await ac.post("/api/v1/auth/otp/send", json={"phone_number": "09876500003"})
        r2 = await ac.post("/api/v1/auth/otp/send", json={"phone_number": "+919876500003"})
        r3 = await ac.post("/api/v1/auth/otp/send", json={"phone_number": "9876500003"})
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers


@pytest.mark.asyncio
async def test_android_otp_send_route_honors_idempotency_key_for_driver_role(db_session, monkeypatch):
    provider = AsyncMock()
    provider.send_verification_otp = AsyncMock(return_value={"success": True, "status": "pending"})
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        headers = {"Idempotency-Key": "otp_driver_android-test-001"}
        payload = {
            "phone_number": "+919876500019",
            "role": "driver",
            "app_hash": "Abcdefghijk",
        }

        first = await ac.post("/api/v1/auth/otp/send", json=payload, headers=headers)
        assert first.status_code == 200, first.text

        retry = await ac.post("/api/v1/auth/otp/send", json=payload, headers=headers)
        assert retry.status_code == 200, retry.text
        assert retry.json() == first.json()

    provider.send_verification_otp.assert_awaited_once_with("+919876500019", app_hash="Abcdefghijk")


@pytest.mark.asyncio
async def test_driver_otp_response_restores_document_onboarding_after_process_restart(db_session, monkeypatch):
    suffix = "8" + str(__import__("uuid").uuid4().int % 1000000000).zfill(9)
    phone = "+91" + suffix
    category = __import__("backend.domain.models", fromlist=["VehicleCategory"]).VehicleCategory(
        code="OTP_RESTART_" + suffix,
        name="OTP Restart Test Category",
        is_active=True,
    )
    db_session.add(category)
    await db_session.flush()

    service = AuthService(db_session)
    registration = await service.register_driver_account(
        phone_number=phone,
        full_name="OTP Restart Driver",
        password="SecurePassword123!",
        license_number="DL-OTP-" + suffix,
        vehicle_type=category.code,
    )
    assert "access_token" not in registration

    with pytest.raises(HTTPException) as login_error:
        await AuthService(db_session).unified_login_authentication(
            login_type="PASSWORD",
            identifier=phone,
            password="SecurePassword123!",
        )
    assert login_error.value.status_code == 403
    assert login_error.value.headers["X-Error-Code"] == "DRIVER_PHONE_NOT_VERIFIED"

    provider = AsyncMock()
    provider.verify_otp = AsyncMock(return_value=True)
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    # A new service instance models a fresh app/backend request; onboarding comes from DB, not Android memory.
    verified = await AuthService(db_session).verify_otp(phone, "123456", role="driver")

    assert verified["requires_driver_onboarding"] is True
    assert verified["is_new_user"] is False
    assert verified["access_token"]
    provider.verify_otp.assert_awaited_once_with(phone, "123456")


@pytest.mark.asyncio
async def test_invalid_android_sms_retriever_app_hash_is_rejected_before_provider_call(db_session, monkeypatch):
    provider = AsyncMock()
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        response = await ac.post(
            "/api/v1/auth/otp/send",
            json={"phone_number": "+919876500021", "role": "driver", "app_hash": "bad"},
        )
    assert response.status_code == 422
    provider.send_verification_otp.assert_not_awaited()
