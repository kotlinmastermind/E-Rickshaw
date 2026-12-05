import pytest
import uuid
from datetime import datetime, timedelta, timezone
from httpx import AsyncClient, ASGITransport

from backend.main import app
from backend.domain.models import User, DriverProfile, Session
from backend.infrastructure.security.crypto import create_jwt_token, hash_secret

@pytest.mark.asyncio
async def test_driver_profile_returns_canonical_and_aliased_ids(db_session):
    """
    ON-02 Contract Verification:
    Ensures GET /api/v1/drivers/profile returns 'id', 'driver_id', and 'user_id'
    with identical values for 'id' and 'driver_id', matching DriverProfile.id.
    """
    suffix = uuid.uuid4().hex[:6]

    driver_user = User(
        phone_number=f"+9198765{suffix[:5]}",
        email=f"profile_test_{suffix}@vaisentra.com",
        full_name=f"Chauffeur {suffix}",
        role="driver",
        is_active=True,
        is_verified=True
    )
    db_session.add(driver_user)
    await db_session.flush()

    driver_profile = DriverProfile(
        user_id=driver_user.id,
        license_number=f"DL-PROF-{suffix.upper()}",
        approval_status="APPROVED"
    )
    db_session.add(driver_profile)
    await db_session.flush()

    session_id = str(uuid.uuid4())
    raw_token = str(uuid.uuid4())
    token_obj = Session(
        id=session_id,
        user_id=driver_user.id,
        token_hash=hash_secret(raw_token),
        is_revoked=False,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db_session.add(token_obj)
    await db_session.commit()

    token = create_jwt_token(user_id=driver_user.id, role="driver", session_id=session_id)
    headers = {"Authorization": f"Bearer {token}"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/v1/drivers/profile", headers=headers)
        assert res.status_code == 200, f"Profile fetch failed: {res.text}"
        data = res.json()

        # Verify key presence and canonical mapping
        assert "id" in data, "Response must include 'id'"
        assert "driver_id" in data, "Response must include 'driver_id'"
        assert "user_id" in data, "Response must include 'user_id'"

        assert data["id"] == driver_profile.id
        assert data["driver_id"] == driver_profile.id
        assert data["id"] == data["driver_id"]
        assert data["user_id"] == driver_user.id
        assert data["full_name"] == driver_user.full_name
        assert data["license_number"] == driver_profile.license_number
        assert data["approval_status"] == "APPROVED"



@pytest.mark.asyncio
async def test_pending_driver_can_read_profile_but_cannot_use_operational_profile_routes(db_session):
    """Pending drivers need a read-only profile after OTP to resume onboarding."""
    suffix = uuid.uuid4().hex[:6]
    driver_user = User(
        phone_number=f"+9198765{suffix[:5]}",
        email=f"pending_profile_{suffix}@vaisentra.com",
        full_name=f"Pending Chauffeur {suffix}",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    db_session.add(driver_user)
    await db_session.flush()

    driver_profile = DriverProfile(
        user_id=driver_user.id,
        license_number=f"DL-PENDING-{suffix.upper()}",
        approval_status="PENDING",
    )
    db_session.add(driver_profile)
    await db_session.flush()

    session_id = str(uuid.uuid4())
    raw_token = str(uuid.uuid4())
    db_session.add(Session(
        id=session_id,
        user_id=driver_user.id,
        token_hash=hash_secret(raw_token),
        is_revoked=False,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    ))
    await db_session.commit()

    token = create_jwt_token(user_id=driver_user.id, role="driver", session_id=session_id)
    headers = {"Authorization": f"Bearer {token}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        profile_response = await client.get("/api/v1/drivers/profile", headers=headers)
        assert profile_response.status_code == 200, profile_response.text
        assert profile_response.json()["approval_status"] == "PENDING"
        assert profile_response.json()["driver_id"] == driver_profile.id

        profile_update = await client.put(
            "/api/v1/drivers/profile",
            headers=headers,
            json={"full_name": "Must Not Change"},
        )
        assert profile_update.status_code == 403

        scorecard_response = await client.get("/api/v1/drivers/scorecard", headers=headers)
        assert scorecard_response.status_code == 403

    await db_session.refresh(driver_user)
    assert driver_user.full_name == f"Pending Chauffeur {suffix}"
