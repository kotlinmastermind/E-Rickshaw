import hashlib
import io
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import select

from backend.api.deps import get_current_admin
from backend.application.services.safety_advanced_service import SafetyAdvancedService
from backend.application.services.tracking_advanced_service import TrackingAdvancedService
from backend.domain.models import (
    AdminPermission,
    AdminRole,
    AdminRolePermission,
    AdminUserRole,
    AudioRecordingSegment,
    AudioRecordingSession,
    CustomerProfile,
    DriverProfile,
    FareRule,
    IncidentReport,
    Payment,
    Ride,
    SavedPaymentMethod,
    Session,
    SupportMessage,
    SupportTicket,
    User,
    VehicleCategory,
    Wallet,
    WalletTransaction,
)
from backend.infrastructure.security.crypto import create_jwt_token, hash_secret
from backend.main import app


async def _create_auth_headers(db_session, user: User, mfa_verified: bool = True) -> dict:
    sess = Session(
        id=str(uuid.uuid4()),
        user_id=user.id,
        token_hash=hash_secret(str(uuid.uuid4())),
        is_revoked=False,
        mfa_verified=mfa_verified,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    db_session.add(sess)
    await db_session.flush()
    token = create_jwt_token(user_id=user.id, role=user.role, session_id=sess.id, token_type="access")
    return {"Authorization": f"Bearer {token}"}


async def _seed_ride_pair(db_session):
    suffix = uuid.uuid4().hex[:6]
    cat = (await db_session.execute(select(VehicleCategory))).scalars().first()
    rule = (await db_session.execute(select(FareRule).where(FareRule.category_id == cat.id))).scalars().first()

    u_cust = User(
        phone_number=f"+91981{suffix}1",
        email=f"cust_{suffix}@test.in",
        full_name="Owner Customer",
        role="customer",
        is_active=True,
        is_verified=True,
        email_verified=True,
    )
    u_drv = User(
        phone_number=f"+91982{suffix}2",
        email=f"drv_{suffix}@test.in",
        full_name="Assigned Driver",
        role="driver",
        is_active=True,
        is_verified=True,
        email_verified=True,
    )
    u_other = User(
        phone_number=f"+91983{suffix}3",
        email=f"other_{suffix}@test.in",
        full_name="Outsider User",
        role="customer",
        is_active=True,
        is_verified=True,
        email_verified=True,
    )
    db_session.add_all([u_cust, u_drv, u_other])
    await db_session.flush()

    cp_owner = CustomerProfile(user_id=u_cust.id)
    cp_other = CustomerProfile(user_id=u_other.id)
    dp_owner = DriverProfile(
        user_id=u_drv.id,
        license_number=f"DL-{suffix}",
        approval_status="APPROVED",
    )
    db_session.add_all([cp_owner, cp_other, dp_owner])
    await db_session.flush()

    ride = Ride(
        id=str(uuid.uuid4()),
        customer_id=cp_owner.id,
        assigned_driver_id=dp_owner.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        status="IN_PROGRESS",
        pickup_address="Connaught Place, New Delhi",
        destination_address="Aerocity, New Delhi",
        pickup_latitude=28.6315,
        pickup_longitude=77.2167,
        destination_latitude=28.5502,
        destination_longitude=77.1213,
        start_otp="4567",
        estimated_distance_km=15.0,
        estimated_duration_minutes=30.0,
        estimated_fare_cents=50000,
        final_fare_cents=50000,
        payment_method="UPI",
        completed_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    db_session.add(ride)
    await db_session.flush()
    return u_cust, u_drv, u_other, cp_owner, dp_owner, ride


@pytest.mark.asyncio
async def test_sec002_audio_consent_role_spoof_session_idor_and_segment_overwrite(db_session):
    u_cust, u_drv, u_other, _, _, ride = await _seed_ride_pair(db_session)
    cust_headers = await _create_auth_headers(db_session, u_cust)
    drv_headers = await _create_auth_headers(db_session, u_drv)
    other_headers = await _create_auth_headers(db_session, u_other)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Role spoofing on consent must be rejected with 403
        spoof_cust = await client.post(
            f"/api/v1/rides/{ride.id}/audio-consent",
            headers=cust_headers,
            json={"consented": True, "role": "DRIVER"},
        )
        assert spoof_cust.status_code == 403

        spoof_drv = await client.post(
            f"/api/v1/rides/{ride.id}/audio-consent",
            headers=drv_headers,
            json={"consented": True, "role": "CUSTOMER"},
        )
        assert spoof_drv.status_code == 403

        spoof_safety = await client.post(
            "/api/v1/safety/recording/consent",
            headers=drv_headers,
            json={"ride_id": ride.id, "role": "CUSTOMER", "consented": True},
        )
        assert spoof_safety.status_code == 403

        # 2. Matching roles succeed
        ok_cust = await client.post(
            f"/api/v1/rides/{ride.id}/audio-consent",
            headers=cust_headers,
            json={"consented": True, "role": "CUSTOMER"},
        )
        assert ok_cust.status_code == 200
        ok_drv = await client.post(
            f"/api/v1/rides/{ride.id}/audio-consent",
            headers=drv_headers,
            json={"consented": True, "role": "DRIVER"},
        )
        assert ok_drv.status_code == 200
        session_id = ok_drv.json()["session_id"]

        # 3. Outsider blocked from start, heartbeat, segment upload, stop
        assert (await client.post(f"/api/v1/audio-recordings/{session_id}/start", headers=other_headers)).status_code == 403
        assert (await client.post(f"/api/v1/audio-recordings/{session_id}/heartbeat", headers=other_headers)).status_code == 403

        seg_data = {
            "sequence": "1",
            "duration_seconds": "12.5",
            "encryption_nonce": "nonce_abc123",
            "encryption_tag": "tag_xyz789",
        }
        other_upload = await client.post(
            f"/api/v1/audio-recordings/{session_id}/segments",
            headers=other_headers,
            data=seg_data,
            files={"file": ("seg1.enc", io.BytesIO(b"ORIGINAL_AUDIO_BYTES"), "application/octet-stream")},
        )
        assert other_upload.status_code == 403
        assert (
            await client.post(
                f"/api/v1/audio-recordings/{session_id}/stop",
                headers=other_headers,
                json={"reason": "malicious"},
            )
        ).status_code == 403

        # 4. Participant starts and uploads segment 1
        assert (await client.post(f"/api/v1/audio-recordings/{session_id}/start", headers=cust_headers)).status_code == 200
        payload_1 = b"CIPHERTEXT_SEGMENT_ONE_PAYLOAD"
        up1 = await client.post(
            f"/api/v1/audio-recordings/{session_id}/segments",
            headers=cust_headers,
            data=seg_data,
            files={"file": ("seg1.enc", io.BytesIO(payload_1), "application/octet-stream")},
        )
        assert up1.status_code == 200
        orig_sha = hashlib.sha256(payload_1).hexdigest()
        assert up1.json()["sha256_hash"] == orig_sha

        # 5. Overwriting segment 1 with different bytes must fail with 409 and preserve original hash
        up_overwrite = await client.post(
            f"/api/v1/audio-recordings/{session_id}/segments",
            headers=drv_headers,
            data=seg_data,
            files={"file": ("seg1.enc", io.BytesIO(b"TAMPERED_REPLACEMENT_BYTES"), "application/octet-stream")},
        )
        assert up_overwrite.status_code == 409

        # 6. Idempotent retry with identical bytes and metadata succeeds without duplicating count
        up_retry = await client.post(
            f"/api/v1/audio-recordings/{session_id}/segments",
            headers=cust_headers,
            data=seg_data,
            files={"file": ("seg1.enc", io.BytesIO(payload_1), "application/octet-stream")},
        )
        assert up_retry.status_code == 200
        assert up_retry.json()["idempotent_replay"] is True

        sess_row = (
            await db_session.execute(select(AudioRecordingSession).where(AudioRecordingSession.session_id == session_id))
        ).scalar_one()
        assert sess_row.total_segments == 1
        seg_row = (
            await db_session.execute(
                select(AudioRecordingSegment).where(
                    AudioRecordingSegment.session_id == session_id,
                    AudioRecordingSegment.segment_sequence == 1,
                )
            )
        ).scalar_one()
        assert seg_row.sha256_hash == orig_sha


@pytest.mark.asyncio
async def test_sec003_trip_share_idor_and_expiry_clamp(db_session):
    u_cust, _, u_other, _, _, ride = await _seed_ride_pair(db_session)
    cust_headers = await _create_auth_headers(db_session, u_cust)
    other_headers = await _create_auth_headers(db_session, u_other)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Outsider cannot create share link
        res_other = await client.post(
            f"/api/v1/rides/{ride.id}/share",
            headers=other_headers,
            json={"expiry_hours": 4},
        )
        assert res_other.status_code == 403

        # Expiry clamped to [1, 24]
        now_before = datetime.now(timezone.utc)
        res_min = await client.post(
            f"/api/v1/rides/{ride.id}/share",
            headers=cust_headers,
            json={"expiry_hours": 0},
        )
        assert res_min.status_code == 200
        exp_min = datetime.fromisoformat(res_min.json()["expires_at"])
        assert timedelta(minutes=55) <= (exp_min - now_before) <= timedelta(hours=1, minutes=5)

        res_max = await client.post(
            f"/api/v1/rides/{ride.id}/share",
            headers=cust_headers,
            json={"expiry_hours": 720},
        )
        assert res_max.status_code == 200
        exp_max = datetime.fromisoformat(res_max.json()["expires_at"])
        assert timedelta(hours=23, minutes=55) <= (exp_max - now_before) <= timedelta(hours=24, minutes=5)


@pytest.mark.asyncio
async def test_sec005_safety_admin_rbac_and_normalized_roles(db_session):
    u_cust, _, u_other, _, _, ride = await _seed_ride_pair(db_session)
    suffix = uuid.uuid4().hex[:6]

    u_admin_no_rbac = User(
        phone_number=f"+91984{suffix}1",
        email=f"adm_norbac_{suffix}@test.in",
        role="admin",
        is_active=True,
        mfa_enabled=True,
    )
    u_superadmin = User(
        phone_number=f"+91984{suffix}2",
        email=f"adm_super_{suffix}@test.in",
        role="Super Administrator",
        is_active=True,
        mfa_enabled=True,
    )
    db_session.add_all([u_admin_no_rbac, u_superadmin])
    await db_session.flush()

    inc = IncidentReport(
        ticket_number=f"INC-SEC-{suffix.upper()}",
        ride_id=ride.id,
        reporter_user_id=u_cust.id,
        reporter_role="CUSTOMER",
        category="OTHER",
        severity="MEDIUM",
        description="Test safety case",
        status="OPEN",
    )
    db_session.add(inc)

    role_obj = AdminRole(id=str(uuid.uuid4()), name=f"safety_admin_{suffix}", is_superuser=True)
    db_session.add(role_obj)
    await db_session.flush()
    db_session.add(AdminUserRole(user_id=u_superadmin.id, role_id=role_obj.id))

    cust_headers = await _create_auth_headers(db_session, u_cust)
    no_rbac_headers = await _create_auth_headers(db_session, u_admin_no_rbac)
    super_headers = await _create_auth_headers(db_session, u_superadmin)
    await db_session.commit()

    # Service-level normalized role checks
    svc = SafetyAdvancedService(db_session)
    assert (await svc.get_incident_tracking(inc.ticket_number, u_superadmin))["ticket_number"] == inc.ticket_number
    with pytest.raises(Exception) as exc_other:
        await svc.get_incident_tracking(inc.ticket_number, u_other)
    assert exc_other.value.status_code == 403

    cases_res = await svc.list_safety_cases_for_admin(u_superadmin)
    assert any(c["ticket_number"] == inc.ticket_number for c in cases_res["incident_cases"])

    # Route-level get_current_admin enforcement
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/safety/admin/cases", headers=cust_headers)).status_code == 403
        assert (await client.get("/api/v1/safety/admin/cases", headers=no_rbac_headers)).status_code == 403
        assert (
            await client.post(
                f"/api/v1/safety/admin/cases/{inc.ticket_number}/resolve",
                headers=cust_headers,
                json={"resolution_notes": "Attempt", "follow_up_action": "NONE"},
            )
        ).status_code == 403

        ok_list = await client.get("/api/v1/safety/admin/cases", headers=super_headers)
        assert ok_list.status_code == 200
        ok_resolve = await client.post(
            f"/api/v1/safety/admin/cases/{inc.ticket_number}/resolve",
            headers=super_headers,
            json={"resolution_notes": "Reviewed and closed", "follow_up_action": "WARNING_ISSUED"},
        )
        assert ok_resolve.status_code == 200
        assert ok_resolve.json()["status"] == "RESOLVED"


@pytest.mark.asyncio
async def test_sec006_ride_tracking_safety_and_split_fare_idors(db_session):
    u_cust, u_drv, u_other, _, _, ride = await _seed_ride_pair(db_session)
    suffix = uuid.uuid4().hex[:6]

    co_passenger_verified = User(
        phone_number=f"+91985{suffix}1",
        email=f"copax_{suffix}@test.in",
        role="customer",
        is_active=True,
        is_verified=True,
    )
    co_passenger_unverified = User(
        phone_number=f"+91985{suffix}2",
        email=f"unver_{suffix}@test.in",
        role="customer",
        is_active=True,
        is_verified=False,
    )
    db_session.add_all([co_passenger_verified, co_passenger_unverified])
    await db_session.flush()
    db_session.add_all([
        CustomerProfile(user_id=co_passenger_verified.id),
        CustomerProfile(user_id=co_passenger_unverified.id),
        Wallet(user_id=co_passenger_verified.id, balance_cents=100000),
        Wallet(user_id=co_passenger_unverified.id, balance_cents=100000),
    ])

    cust_headers = await _create_auth_headers(db_session, u_cust)
    other_headers = await _create_auth_headers(db_session, u_other)
    copax_headers = await _create_auth_headers(db_session, co_passenger_verified)
    unver_headers = await _create_auth_headers(db_session, co_passenger_unverified)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Outsider blocked across ride billing, invoice, dispute, lost-item, contact, safety endpoints
        assert (await client.get(f"/api/v1/rides/{ride.id}/fare-breakdown", headers=other_headers)).status_code == 403
        assert (await client.get(f"/api/v1/rides/{ride.id}/route-change-explanation", headers=other_headers)).status_code == 403
        assert (await client.get(f"/api/v1/rides/{ride.id}/split-fare", headers=other_headers)).status_code == 403
        assert (await client.get(f"/api/v1/rides/{ride.id}/tax-invoice", headers=other_headers)).status_code == 403
        assert (
            await client.post(
                f"/api/v1/rides/{ride.id}/send-invoice-email",
                headers=other_headers,
                json={"recipient_email": "evil@attacker.com"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/rides/{ride.id}/disputes",
                headers=other_headers,
                json={"dispute_reason": "OVERCHARGE", "claimed_amount_cents": 10000, "customer_comment": "IDOR probe"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/rides/{ride.id}/lost-item",
                headers=other_headers,
                json={"item_type": "BAG", "description": "Probe", "seat_location": "BACK", "contact_phone": "+919800000000"},
            )
        ).status_code == 403
        assert (await client.get(f"/api/v1/rides/{ride.id}/driver-contact", headers=other_headers)).status_code == 403
        assert (
            await client.post(
                "/api/v1/safety/anomaly/route",
                headers=other_headers,
                json={"ride_id": ride.id, "current_lat": 28.6, "current_lng": 77.2},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/safety/drivers/block",
                headers=other_headers,
                json={"driver_id": ride.assigned_driver_id, "ride_id": ride.id, "reason": "IDOR probe"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/safety/incidents/unsafe-vehicle",
                headers=other_headers,
                json={"ride_id": ride.id, "defect_type": "BRAKES", "description": "IDOR probe"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/safety/incidents/harassment",
                headers=other_headers,
                json={"ride_id": ride.id, "perpetrator_role": "DRIVER", "description": "IDOR probe"},
            )
        ).status_code == 403

        # 2. Legitimate ride customer succeeds on those endpoints
        assert (await client.get(f"/api/v1/rides/{ride.id}/fare-breakdown", headers=cust_headers)).status_code == 200
        assert (await client.get(f"/api/v1/rides/{ride.id}/route-change-explanation", headers=cust_headers)).status_code == 200
        assert (await client.get(f"/api/v1/rides/{ride.id}/tax-invoice", headers=cust_headers)).status_code == 200
        assert (
            await client.post(
                f"/api/v1/rides/{ride.id}/send-invoice-email",
                headers=cust_headers,
                json={"recipient_email": u_cust.email},
            )
        ).status_code == 200
        assert (
            await client.post(
                f"/api/v1/rides/{ride.id}/disputes",
                headers=cust_headers,
                json={"dispute_reason": "OVERCHARGE", "claimed_amount_cents": 5000, "customer_comment": "Legit dispute"},
            )
        ).status_code == 200
        assert (
            await client.post(
                f"/api/v1/rides/{ride.id}/lost-item",
                headers=cust_headers,
                json={"item_type": "WALLET", "description": "Black wallet", "seat_location": "REAR", "contact_phone": u_cust.phone_number},
            )
        ).status_code == 200
        assert (await client.get(f"/api/v1/rides/{ride.id}/driver-contact", headers=cust_headers)).status_code == 200

        # 3. Split-fare IDOR and unverified UPI direct flip prevention
        init_res = await client.post(
            f"/api/v1/rides/{ride.id}/split-fare",
            headers=cust_headers,
            json={
                "splits": [
                    {"phone": co_passenger_verified.phone_number, "name": "Verified CoPax", "amount_cents": 15000},
                    {"phone": co_passenger_unverified.phone_number, "name": "Unverified CoPax", "amount_cents": 15000},
                ]
            },
        )
        assert init_res.status_code == 200
        splits = init_res.json()
        split_verified_id = splits[0]["split_id"]
        split_unverified_id = splits[1]["split_id"]

        # Outsider cannot respond or pay
        assert (
            await client.post(
                f"/api/v1/rides/split-fare/{split_verified_id}/respond",
                headers=other_headers,
                json={"action": "ACCEPT"},
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/rides/split-fare/{split_verified_id}/pay",
                headers=other_headers,
                json={"payment_method": "WALLET"},
            )
        ).status_code == 403

        # Unverified phone user cannot ACCEPT split invite
        assert (
            await client.post(
                f"/api/v1/rides/split-fare/{split_unverified_id}/respond",
                headers=unver_headers,
                json={"action": "ACCEPT"},
            )
        ).status_code == 403

        # Verified co-passenger CANNOT mark UPI split share as PAID without verified payment
        upi_unverified = await client.post(
            f"/api/v1/rides/split-fare/{split_verified_id}/pay",
            headers=copax_headers,
            json={"payment_method": "UPI"},
        )
        assert upi_unverified.status_code in (400, 402)

        # Bogus payment_id also rejected with 402
        upi_bogus = await client.post(
            f"/api/v1/rides/split-fare/{split_verified_id}/pay",
            headers=copax_headers,
            json={"payment_method": "UPI", "payment_id": "pay_forged_123"},
        )
        assert upi_bogus.status_code == 402

        # Verified co-passenger paying via WALLET succeeds and debits wallet
        wallet_pay = await client.post(
            f"/api/v1/rides/split-fare/{split_verified_id}/pay",
            headers=copax_headers,
            json={"payment_method": "WALLET"},
        )
        assert wallet_pay.status_code == 200
        assert wallet_pay.json()["status"] == "PAID"

        # Verified payment row allows UPI split completion
        pay_row = Payment(
            id=str(uuid.uuid4()),
            ride_id=ride.id,
            user_id=co_passenger_verified.id,
            amount_cents=15000,
            currency="INR",
            status="CAPTURED",
            purpose="RIDE_PAYMENT",
            payment_method="UPI",
            provider_name="RAZORPAY",
            provider_payment_id=f"pay_real_{suffix}",
            idempotency_key=f"idem_split_upi_{suffix}",
        )
        db_session.add(pay_row)
        await db_session.commit()

        # Re-create another split for verified UPI completion check
        init_res2 = await client.post(
            f"/api/v1/rides/{ride.id}/split-fare",
            headers=cust_headers,
            json={"splits": [{"phone": co_passenger_verified.phone_number, "name": "CoPax 2", "amount_cents": 15000}]},
        )
        assert init_res2.status_code == 200
        split_upi_id = init_res2.json()[0]["split_id"]
        upi_ok = await client.post(
            f"/api/v1/rides/split-fare/{split_upi_id}/pay",
            headers=copax_headers,
            json={"payment_method": "UPI", "payment_id": pay_row.id},
        )
        assert upi_ok.status_code == 200
        assert upi_ok.json()["status"] == "PAID"


@pytest.mark.asyncio
async def test_sec007_profile_email_and_phone_mutation_controls(db_session):
    u_cust, u_drv, u_other, _, _, _ = await _seed_ride_pair(db_session)
    cust_headers = await _create_auth_headers(db_session, u_cust)
    drv_headers = await _create_auth_headers(db_session, u_drv)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Driver cannot mutate phone_number
        res_drv_phone = await client.put(
            "/api/v1/drivers/profile",
            headers=drv_headers,
            json={"phone_number": "+919999999999"},
        )
        assert res_drv_phone.status_code == 400

        # Driver duplicate email rejected with 409
        res_drv_dup_email = await client.put(
            "/api/v1/drivers/profile",
            headers=drv_headers,
            json={"email": u_other.email},
        )
        assert res_drv_dup_email.status_code == 409

        # Driver email change resets email_verified to False
        res_drv_ok = await client.put(
            "/api/v1/drivers/profile",
            headers=drv_headers,
            json={"email": f"new_drv_{uuid.uuid4().hex[:6]}@test.in"},
        )
        assert res_drv_ok.status_code == 200
        assert res_drv_ok.json()["email_verified"] is False
        await db_session.refresh(u_drv)
        assert u_drv.email_verified is False

        # Customer duplicate email rejected with 409
        res_cust_dup_email = await client.put(
            "/api/v1/customers/profile",
            headers=cust_headers,
            json={"email": u_other.email},
        )
        assert res_cust_dup_email.status_code == 409

        # Customer email change resets email_verified to False
        res_cust_ok = await client.put(
            "/api/v1/customers/profile",
            headers=cust_headers,
            json={"email": f"new_cust_{uuid.uuid4().hex[:6]}@test.in"},
        )
        assert res_cust_ok.status_code == 200
        assert res_cust_ok.json()["email_verified"] is False
        await db_session.refresh(u_cust)
        assert u_cust.email_verified is False


@pytest.mark.asyncio
async def test_arch011_and_arch012_support_messages_and_wallet_export_autotopup(db_session):
    u_cust, _, u_other, _, _, _ = await _seed_ride_pair(db_session)
    suffix = uuid.uuid4().hex[:6]
    u_admin = User(
        phone_number=f"+91986{suffix}9",
        email=f"sup_adm_{suffix}@test.in",
        role="admin",
        is_active=True,
        mfa_enabled=True,
    )
    db_session.add(u_admin)
    await db_session.flush()

    ticket = SupportTicket(
        ticket_number=f"TCK-MSG-{suffix.upper()}",
        user_id=u_cust.id,
        category="RIDE_INQUIRY",
        subject="Missing receipt",
        status="OPEN",
    )
    db_session.add(ticket)
    await db_session.flush()

    db_session.add_all([
        SupportMessage(
            ticket_id=ticket.id,
            sender_user_id=u_cust.id,
            sender_role="CUSTOMER",
            message="Please send my receipt.",
            is_internal_only=False,
        ),
        SupportMessage(
            ticket_id=ticket.id,
            sender_user_id=u_admin.id,
            sender_role="ADMIN",
            message="Internal agent note: verified ride.",
            is_internal_only=True,
        ),
    ])

    wallet = Wallet(user_id=u_cust.id, balance_cents=25000)
    wallet_other = Wallet(user_id=u_other.id, balance_cents=99900)
    db_session.add_all([wallet, wallet_other])
    await db_session.flush()

    db_session.add_all([
        WalletTransaction(
            wallet_id=wallet.id,
            transaction_type="CREDIT",
            amount_cents=25000,
            balance_after_cents=25000,
            source="TOP_UP",
            idempotency_key=f"tx_owner_{suffix}",
            description="Owner verified top-up",
        ),
        WalletTransaction(
            wallet_id=wallet_other.id,
            transaction_type="CREDIT",
            amount_cents=99900,
            balance_after_cents=99900,
            source="TOP_UP",
            idempotency_key=f"tx_other_{suffix}",
            description="SECRET_OTHER_USER_TX",
        ),
    ])

    other_saved_method = SavedPaymentMethod(
        user_id=u_other.id,
        method_type="UPI_VPA",
        brand="BHIM_UPI",
        last4="0000",
        vpa_address="other@upi",
        provider_token_id=f"tok_other_{suffix}",
    )
    own_saved_method = SavedPaymentMethod(
        user_id=u_cust.id,
        method_type="UPI_VPA",
        brand="BHIM_UPI",
        last4="0000",
        vpa_address="owner@upi",
        provider_token_id=f"tok_owner_{suffix}",
    )
    db_session.add_all([other_saved_method, own_saved_method])

    cust_headers = await _create_auth_headers(db_session, u_cust)
    other_headers = await _create_auth_headers(db_session, u_other)
    admin_headers = await _create_auth_headers(db_session, u_admin)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Support messages route
        assert (await client.get(f"/api/v1/support/tickets/{ticket.id}/messages", headers=other_headers)).status_code == 403

        owner_msgs = await client.get(f"/api/v1/support/tickets/{ticket.id}/messages", headers=cust_headers)
        assert owner_msgs.status_code == 200
        assert len(owner_msgs.json()) == 1
        assert owner_msgs.json()[0]["message_text"] == "Please send my receipt."

        # Staff visibility is intentionally excluded from customer-facing routes.
        # Admin replies are served by the separately permission-gated /admin/support API.
        admin_msgs = await client.get(f"/api/v1/support/tickets/{ticket.id}/messages", headers=admin_headers)
        assert admin_msgs.status_code == 403

        # Wallet CSV export
        csv_res = await client.get("/api/v1/wallets/export", headers=cust_headers)
        assert csv_res.status_code == 200
        assert "text/csv" in csv_res.headers.get("content-type", "")
        assert "Owner verified top-up" in csv_res.text
        assert "SECRET_OTHER_USER_TX" not in csv_res.text

        # Wallet auto-topup config validation & IDOR check
        bad_amt = await client.post(
            "/api/v1/wallets/auto-topup/config",
            headers=cust_headers,
            json={"enabled": True, "threshold_cents": 20000, "amount_cents": 500},
        )
        assert bad_amt.status_code == 422

        idor_method = await client.post(
            "/api/v1/wallets/auto-topup/config",
            headers=cust_headers,
            json={"enabled": True, "threshold_cents": 20000, "amount_cents": 100000, "method_id": other_saved_method.id},
        )
        assert idor_method.status_code == 403

        ok_cfg = await client.post(
            "/api/v1/wallets/auto-topup/config",
            headers=cust_headers,
            json={"enabled": True, "threshold_cents": 30000, "amount_cents": 150000, "method_id": own_saved_method.id},
        )
        assert ok_cfg.status_code == 200
        assert ok_cfg.json()["auto_topup_enabled"] is True
        assert ok_cfg.json()["threshold_cents"] == 30000
        assert ok_cfg.json()["amount_cents"] == 150000

        # Ensure auto-topup config did NOT credit wallet balance
        await db_session.refresh(wallet)
        assert wallet.balance_cents == 25000
        assert wallet.auto_topup_enabled is True
        assert wallet.auto_topup_method_id == own_saved_method.id
