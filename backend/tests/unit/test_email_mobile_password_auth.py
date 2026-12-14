import pytest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from httpx import AsyncClient, ASGITransport
from backend.domain.models import User, Session
from backend.infrastructure.security.crypto import create_jwt_token, decode_jwt_token, hash_password, hash_secret
from backend.main import app
from backend.application.services.user_governance_service import UserGovernanceService

@pytest.mark.asyncio
async def test_customer_signup_and_login_with_email_and_mobile(db_session):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. Customer Sign Up with Email and Password
        uid = uuid.uuid4().hex[:8]
        cust_email = f"test_commuter_{uid}@erickshaw.in"
        cust_phone = "+919876599999"
        signup_res = await ac.post("/api/v1/auth/signup/customer", json={
            "full_name": "Rohan Verma",
            "email": cust_email,
            "phone_number": cust_phone,
            "password": "Password1234"
        })
        assert signup_res.status_code == 200, signup_res.text
        data = signup_res.json()
        assert "access_token" in data
        assert data["user"]["role"] == "customer"

        # 2. Login using Email + Password
        login_email_res = await ac.post("/api/v1/auth/login", json={
            "identifier": cust_email,
            "password": "Password1234"
        })
        assert login_email_res.status_code == 200, login_email_res.text
        assert "access_token" in login_email_res.json()

        # 3. Login using Mobile Phone + Password (10 digits without +91)
        login_phone_res = await ac.post("/api/v1/auth/login", json={
            "identifier": "9876599999",
            "password": "Password1234"
        })
        assert login_phone_res.status_code == 200, login_phone_res.text
        assert "access_token" in login_phone_res.json()

        # 4. Login with invalid password fails
        bad_pw_res = await ac.post("/api/v1/auth/login", json={
            "identifier": cust_email,
            "password": "WrongPassword"
        })
        assert bad_pw_res.status_code == 401

@pytest.mark.asyncio
async def test_password_governance_session_is_24_hours_and_refresh_token_is_bound(db_session):
    uid = uuid.uuid4().hex
    user = User(
        id=uid,
        email=f"mobile_governance_{uid[:8]}@vaisentra.in",
        phone_number=f"+9198{uid[:8]}",
        full_name="Password Session Test",
        role="customer",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()

    started_at = datetime.now(timezone.utc)
    access_token, refresh_token = await UserGovernanceService(db_session)._issue_mobile_session(user)
    claims = decode_jwt_token(refresh_token)
    session = await db_session.get(Session, claims["session_id"])

    assert access_token
    assert session is not None
    assert session.token_hash == hash_secret(refresh_token)
    session_expiry = session.expires_at
    if session_expiry.tzinfo is None:
        session_expiry = session_expiry.replace(tzinfo=timezone.utc)
    assert abs((session_expiry - (started_at + timedelta(hours=24))).total_seconds()) < 5
    assert abs(int(claims["exp"]) - int(session_expiry.timestamp())) <= 1


@pytest.mark.asyncio
async def test_driver_signup_and_login_with_mobile(db_session, monkeypatch):
    from backend.application.services import auth_service

    provider = AsyncMock()
    provider.verify_otp = AsyncMock(return_value=True)
    monkeypatch.setattr(auth_service, "get_sms_provider", lambda: provider)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        driver_phone = "+919999888877"
        uid = uuid.uuid4().hex[:8]
        driver_email = f"driver_{uid}@erickshaw.in"
        
        signup_res = await ac.post("/api/v1/auth/signup/driver", json={
            "full_name": "Sunil Pilot",
            "phone_number": driver_phone,
            "email": driver_email,
            "password": "PilotPassword2026",
            "license_number": f"DL-TEST-{uid}",
            "vehicle_type": "SEDAN"
        })
        assert signup_res.status_code == 200, signup_res.text
        data = signup_res.json()
        assert "access_token" not in data
        assert data["phone_verification_required"] is True
        assert data["user"]["role"] == "driver"

        # Password login is blocked until driver phone is verified with OTP
        blocked_login_res = await ac.post("/api/v1/auth/login", json={
            "identifier": "9999888877",
            "password": "PilotPassword2026"
        })
        assert blocked_login_res.status_code == 403
        assert blocked_login_res.headers.get("X-Error-Code") == "DRIVER_PHONE_NOT_VERIFIED"

        # Verify mobile via OTP
        otp_verify_res = await ac.post("/api/v1/auth/otp/verify", json={
            "phone_number": driver_phone,
            "otp_code": "123456",
            "role": "driver"
        })
        assert otp_verify_res.status_code == 200, otp_verify_res.text
        assert otp_verify_res.json()["requires_driver_onboarding"] is True

        # Login using mobile
        login_res = await ac.post("/api/v1/auth/login", json={
            "identifier": "9999888877",
            "password": "PilotPassword2026"
        })
        assert login_res.status_code == 200, login_res.text
        assert login_res.json()["user"]["role"] == "driver"

@pytest.mark.asyncio
async def test_otp_endpoints_active_and_bypass_deleted(db_session, monkeypatch):
    """
    Verifies that:
    1. /api/v1/auth/otp/request and /api/v1/auth/otp/verify endpoints are active.
    2. Old hardcoded OTP bypass (123456) is completely deleted (returns 401 unauthorized).
    3. Proper Twilio verification check works seamlessly.
    """
    from unittest.mock import AsyncMock
    from backend.integrations.sms.provider import get_sms_provider

    provider = get_sms_provider()
    # Mock Twilio Verify response
    monkeypatch.setattr(provider, "send_verification_otp", AsyncMock(return_value={"success": True, "status": "pending"}))
    monkeypatch.setattr(provider, "verify_otp", AsyncMock(return_value=False))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Request OTP
        r1 = await ac.post("/api/v1/auth/otp/request", json={"phone_number": "+919876543210"})
        assert r1.status_code == 200, r1.text
        assert "Verification passcode dispatched" in r1.json()["message"]

        # Verify that hardcoded bypass 123456 FAILS (verify_otp returns False)
        r2 = await ac.post("/api/v1/auth/otp/verify", json={"phone_number": "+919876543210", "otp_code": "123456"})
        assert r2.status_code == 401, "Expected 401 Unauthorized because hardcoded 123456 bypass must be deleted!"

        # Now mock successful Twilio approval
        monkeypatch.setattr(provider, "verify_otp", AsyncMock(return_value=True))
        r3 = await ac.post("/api/v1/auth/otp/verify", json={"phone_number": "+919876543210", "otp_code": "981240", "full_name": "Test Twilio Rider"})
        assert r3.status_code == 200, r3.text
        data = r3.json()
        assert "access_token" in data
        assert data["user"]["full_name"] == "Test Twilio Rider"


@pytest.mark.asyncio
async def test_no_cross_country_code_collision(db_session, monkeypatch):
    """+19876543210 must never match or authenticate +919876543210."""
    import backend.application.services.auth_service as auth_service_mod

    provider = AsyncMock()
    provider.verify_otp = AsyncMock(return_value=True)
    monkeypatch.setattr(auth_service_mod, "get_sms_provider", lambda: provider)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        signup_res = await ac.post("/api/v1/auth/signup/customer", json={
            "full_name": "India User",
            "email": f"in_user_{uuid.uuid4().hex[:6]}@erickshaw.in",
            "phone_number": "+919876543210",
            "password": "StrongIndiaPass123!",
        })
        assert signup_res.status_code == 200, signup_res.text
        india_user_id = signup_res.json()["user"]["id"]

        # Password login with US number sharing last 10 digits must fail
        us_login = await ac.post("/api/v1/auth/login", json={
            "identifier": "+19876543210",
            "password": "StrongIndiaPass123!",
        })
        assert us_login.status_code == 401

        # OTP verify with US number must create/authenticate a distinct +1 user
        us_otp = await ac.post("/api/v1/auth/otp/verify", json={
            "phone_number": "+19876543210",
            "otp_code": "654321",
            "full_name": "US User",
        })
        assert us_otp.status_code == 200, us_otp.text
        us_data = us_otp.json()
        assert us_data["user"]["id"] != india_user_id
        assert us_data["user"]["phone_number"] == "+19876543210"


@pytest.mark.asyncio
async def test_change_password_requires_current_password_and_revokes_other_sessions(db_session):
    uid = uuid.uuid4().hex[:8]
    email = f"chpw_{uid}@erickshaw.in"
    phone = f"+9197{uuid.uuid4().int % 100000000:08d}"
    old_pw = "OldPassword1234!"
    new_pw = "NewPassword5678!"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        s1 = await ac.post("/api/v1/auth/signup/customer", json={
            "full_name": "Password Change User",
            "email": email,
            "phone_number": phone,
            "password": old_pw,
        })
        assert s1.status_code == 200, s1.text
        access1 = s1.json()["access_token"]
        refresh1 = s1.json()["refresh_token"]

        s2 = await ac.post("/api/v1/auth/login", json={
            "identifier": email,
            "password": old_pw,
        })
        assert s2.status_code == 200, s2.text
        access2 = s2.json()["access_token"]

        # Missing current_password rejected
        missing_res = await ac.post(
            "/api/v1/auth/change-password",
            json={"new_password": new_pw},
            headers={"Authorization": f"Bearer {access2}"},
        )
        assert missing_res.status_code in (400, 401, 422)

        # Wrong current_password rejected
        wrong_res = await ac.post(
            "/api/v1/auth/change-password",
            json={"current_password": "WrongPassword999!", "new_password": new_pw},
            headers={"Authorization": f"Bearer {access2}"},
        )
        assert wrong_res.status_code == 401

        # Correct current_password updates password and revokes other sessions
        ok_res = await ac.post(
            "/api/v1/auth/change-password",
            json={"current_password": old_pw, "new_password": new_pw},
            headers={"Authorization": f"Bearer {access2}"},
        )
        assert ok_res.status_code == 200, ok_res.text

        # Other session access & refresh tokens are revoked
        me1 = await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access1}"})
        assert me1.status_code == 401
        ref1 = await ac.post("/api/v1/auth/token/refresh", json={"refresh_token": refresh1})
        assert ref1.status_code == 401

        # Current session stays valid & new password works
        me2 = await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access2}"})
        assert me2.status_code == 200
        login_new = await ac.post("/api/v1/auth/login", json={"identifier": email, "password": new_pw})
        assert login_new.status_code == 200


@pytest.mark.asyncio
async def test_password_reset_with_otp_end_to_end_and_policy(db_session, monkeypatch):
    import backend.application.services.auth_service as auth_service_mod

    uid = uuid.uuid4().hex[:8]
    phone = f"+9196{uuid.uuid4().int % 100000000:08d}"
    old_pw = "InitialPass1234!"
    new_pw = "ResetStrongPass987!"

    provider = AsyncMock()
    provider.verify_otp = AsyncMock(return_value=False)
    monkeypatch.setattr(auth_service_mod, "get_sms_provider", lambda: provider)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        reg = await ac.post("/api/v1/auth/signup/customer", json={
            "full_name": "Reset OTP User",
            "email": f"reset_otp_{uid}@erickshaw.in",
            "phone_number": phone,
            "password": old_pw,
        })
        assert reg.status_code == 200, reg.text
        old_access = reg.json()["access_token"]
        old_refresh = reg.json()["refresh_token"]

        # Short password (< 12 chars) rejected
        short_res = await ac.post("/api/v1/auth/password/reset-with-otp", json={
            "phone_number": phone,
            "otp_code": "123456",
            "new_password": "Short123!",
        })
        assert short_res.status_code in (400, 422)

        # Invalid OTP rejected
        bad_otp = await ac.post("/api/v1/auth/password/reset-with-otp", json={
            "phone_number": phone,
            "otp_code": "000000",
            "new_password": new_pw,
        })
        assert bad_otp.status_code == 401

        # Valid OTP resets password, revokes old session, and issues fresh tokens
        provider.verify_otp = AsyncMock(return_value=True)
        reset_res = await ac.post("/api/v1/auth/password/reset-with-otp", json={
            "phone_number": phone,
            "otp_code": "654321",
            "new_password": new_pw,
        })
        assert reset_res.status_code == 200, reset_res.text
        reset_data = reset_res.json()
        assert "access_token" in reset_data
        assert "refresh_token" in reset_data

        # Old session is revoked
        assert (await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_access}"})).status_code == 401
        assert (await ac.post("/api/v1/auth/token/refresh", json={"refresh_token": old_refresh})).status_code == 401

        # New session and new password work
        assert (await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {reset_data['access_token']}"})).status_code == 200
        assert (await ac.post("/api/v1/auth/login", json={"identifier": phone, "password": new_pw})).status_code == 200
        assert (await ac.post("/api/v1/auth/login", json={"identifier": phone, "password": old_pw})).status_code == 401


@pytest.mark.asyncio
async def test_refresh_token_legacy_and_hash_prefix_cannot_bypass(db_session):
    uid = str(uuid.uuid4())
    user = User(
        id=uid,
        phone_number=f"+9194{uuid.uuid4().int % 100000000:08d}",
        email=f"legacy_{uid[:8]}@erickshaw.in",
        full_name="Legacy Prefix Test",
        role="customer",
        is_active=True,
        password_hash=hash_password("ValidPass1234!"),
    )
    db_session.add(user)
    await db_session.flush()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        for prefix in ("legacy:fake_hash", "hash_fake_hash"):
            sid = str(uuid.uuid4())
            sess = Session(
                id=sid,
                user_id=uid,
                token_hash=f"{prefix}_{sid[:8]}",
                is_revoked=False,
                expires_at=datetime.now(timezone.utc) + timedelta(days=7),
            )
            db_session.add(sess)
            await db_session.commit()

            forged_refresh = create_jwt_token(user_id=uid, role="customer", session_id=sid, token_type="refresh")
            res = await ac.post("/api/v1/auth/token/refresh", json={"refresh_token": forged_refresh})
            assert res.status_code == 401


