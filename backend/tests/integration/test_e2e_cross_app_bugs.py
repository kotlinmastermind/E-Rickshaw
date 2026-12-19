"""
End-to-End Cross-App Integration Tests (Rider <-> Backend <-> Driver <-> Admin).
Verifies fixes across:
- Driver vehicle registration (pending admin activation) & Admin Fleet activation/assignment
- Active ride payload (destination coords, vehicle plate/model, customer-only start_otp)
- Ride completion receipt & payment status (CASH vs cashless)
- Driver no-show WebSocket broadcast
- Shared Eco-Pool booking (id == pooled_trip_id, dispatch linking PooledTrip.driver_id,
  GET /pools/active for customer & driver, occupancy BOARDED/ALIGHTED, chat messages GET/POST)
- Decimal fare rule serialization
"""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.main import app
from backend.infrastructure.security.crypto import create_jwt_token
from backend.domain.models import (
    AdminRole,
    AdminUserRole,
    CustomerProfile,
    DriverAvailability,
    DriverLocation,
    DriverProfile,
    DriverServiceAreaAssignment,
    DriverVehicleAssignment,
    FareRule,
    GeofenceZone,
    PooledTrip,
    Ride,
    RideAssignment,
    Session,
    User,
    Vehicle,
    VehicleCategory,
)
from backend.application.services.driver_trip_operations_service import DriverTripOperationsService
from backend.application.services.fare_service import FareService
from backend.application.services.live_location_service import LiveLocationService
from backend.application.services.ride_service import RideService
from backend.application.services.smart_dispatch_service import SmartDispatchService
from backend.api.routes.ws import ws_manager
from backend.api.routes.admin import get_live_mobility_feed


async def _create_session_headers(db_session, user: User) -> dict[str, str]:
    token_hash = hashlib.sha256(str(uuid.uuid4()).encode()).hexdigest()
    sess = Session(
        id=str(uuid.uuid4()),
        user_id=user.id,
        token_hash=token_hash,
        is_revoked=False,
        mfa_verified=True,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    db_session.add(sess)
    await db_session.flush()
    jwt_token = create_jwt_token(user_id=user.id, role=user.role, session_id=sess.id)
    return {"Authorization": f"Bearer {jwt_token}"}


@pytest.mark.asyncio
async def test_pending_driver_can_register_vehicle_without_becoming_operational(db_session):
    uid = uuid.uuid4().hex[:6]
    category = VehicleCategory(
        id=str(uuid.uuid4()),
        code=f"PENDING_EV_{uid}",
        name="Pending Driver Electric",
        capacity=3,
        is_active=True,
    )
    driver_user = User(
        phone_number=f"+91971{uid}11",
        full_name="Pending Pilot",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([category, driver_user])
    await db_session.flush()

    driver_profile = DriverProfile(
        id=str(uuid.uuid4()),
        user_id=driver_user.id,
        license_number=f"DL-PENDING-{uid}",
        approval_status="PENDING",
        preferred_vehicle_categories="",
    )
    db_session.add(driver_profile)
    headers = await _create_session_headers(db_session, driver_user)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # The Android RC/Fitness screen submits vehicle details before Admin approval.
        vehicle_res = await client.put(
            "/api/v1/drivers/vehicle",
            headers=headers,
            json={
                "category_id": category.id,
                "license_plate": f"BR01PN{uid[:4].upper()}",
                "model": "Electric Rickshaw",
                "rc_number": f"BR01RC{uid[:6].upper()}",
                "color": "Green",
                "year": 2025,
            },
        )
        assert vehicle_res.status_code == 200
        vehicle_body = vehicle_res.json()
        assert vehicle_body["category_id"] == category.id
        assert vehicle_body["is_active"] is False
        assert vehicle_body["status"] == "PENDING_VERIFICATION"

        # Vehicle registration must not silently approve or activate the driver.
        assert driver_profile.approval_status == "PENDING"

        # Pending drivers remain blocked from online duty and operational inspections.
        online_res = await client.post(
            "/api/v1/drivers/availability",
            headers=headers,
            json={"is_online": True},
        )
        assert online_res.status_code == 403
        assert online_res.json()["detail"].startswith("Driver must be approved")

        inspection_res = await client.post(
            "/api/v1/drivers/duty/vehicle-inspection",
            headers=headers,
            json={"tyre_pressure_ok": True, "lights_ok": True, "brake_buzzer_ok": True},
        )
        assert inspection_res.status_code == 403
        assert "not operational" in inspection_res.json()["detail"].lower()

    # Admin live-feed must expose registration data while keeping the vehicle
    # inactive and the assignment non-operational until explicit fleet activation.
    feed = await get_live_mobility_feed(limit=200, admin=driver_user, db=db_session)
    pending_pilot = next(item for item in feed["drivers"] if item["id"] == driver_profile.id)
    assert pending_pilot["plate"] == f"BR01PN{uid[:4].upper()}"
    assert pending_pilot["category"] == category.name
    assert pending_pilot["vehicle_assignment_status"] == "PENDING_ACTIVATION"
    assert pending_pilot["vehicle_is_active"] is False

@pytest.mark.asyncio
async def test_e2e_fleet_activation_ride_receipt_cash_and_noshow_broadcast(db_session, verified_vehicle_routing, monkeypatch):
    uid = uuid.uuid4().hex[:6]

    zone = (
        await db_session.execute(
            select(GeofenceZone).where(
                GeofenceZone.city_code == "DELHI_NCR",
                GeofenceZone.zone_type == "SERVICE_AREA",
                GeofenceZone.is_active.is_(True),
            )
        )
    ).scalars().first()
    assert zone is not None

    cat = VehicleCategory(id=str(uuid.uuid4()), code=f"E2E_EV_{uid}", name="E2E Electric", capacity=3, is_active=True)
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=str(uuid.uuid4()),
        category_id=cat.id,
        city_code="DELHI_NCR",
        base_fare_cents=1250,
        per_km_cents=1050,
        per_minute_cents=150,
        minimum_fare_cents=2550,
        is_active=True,
        workflow_status="ACTIVE",
    )
    db_session.add(rule)

    admin_user = User(phone_number=f"+91970{uid}00", full_name="Fleet Admin", role="admin", is_active=True, is_verified=True, mfa_enabled=True)
    cust_user = User(phone_number=f"+91970{uid}01", full_name="Aarav Rider", role="customer", is_active=True, is_verified=True)
    drv_user = User(phone_number=f"+91970{uid}02", full_name="Vikram Pilot", role="driver", is_active=True, is_verified=True)
    db_session.add_all([admin_user, cust_user, drv_user])
    await db_session.flush()

    super_role = AdminRole(name=f"e2e_super_{uid}", description="E2E Super Admin", is_superuser=True)
    db_session.add(super_role)
    await db_session.flush()
    db_session.add(AdminUserRole(user_id=admin_user.id, role_id=super_role.id))

    cust_prof = CustomerProfile(user_id=cust_user.id, preferred_payment_method="CASH")
    drv_prof = DriverProfile(
        id=str(uuid.uuid4()),
        user_id=drv_user.id,
        license_number=f"DL-E2E-{uid}",
        approval_status="APPROVED",
        preferred_vehicle_categories=cat.id,
    )
    db_session.add_all([cust_prof, drv_prof])
    await db_session.flush()

    db_session.add(DriverServiceAreaAssignment(driver_id=drv_prof.id, service_area_id=zone.id, is_active=True))
    db_session.add(DriverAvailability(driver_id=drv_prof.id, is_online=True, is_busy=False))
    db_session.add(DriverLocation(driver_id=drv_prof.id, latitude=28.6139, longitude=77.2090))

    admin_headers = await _create_session_headers(db_session, admin_user)
    cust_headers = await _create_session_headers(db_session, cust_user)
    drv_headers = await _create_session_headers(db_session, drv_user)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Decimal fare rules serialize as floats without breaking client schema
        rules_res = await client.get("/api/v1/fares/rules")
        assert rules_res.status_code == 200
        matched_rule = next(r for r in rules_res.json() if r["id"] == rule.id)
        assert matched_rule["base_fare_rupees"] == 12.5
        assert matched_rule["minimum_fare_rupees"] == 25.5

        # 2. Driver registers real vehicle -> stays PENDING_VERIFICATION (inactive) until Admin activates
        plate = f"BR01AB{uid[:4].upper()}"
        veh_reg = await client.put(
            "/api/v1/drivers/vehicle",
            headers=drv_headers,
            json={
                "license_plate": plate,
                "model": "Tata Tigor EV",
                "rc_number": f"BR01RC{uid[:6].upper()}",
                "permit_number": f"PERM{uid[:6].upper()}",
                "color": "Teal",
                "year": 2025,
                "category_id": cat.id,
            },
        )
        assert veh_reg.status_code == 200
        veh_body = veh_reg.json()
        assert veh_body["is_active"] is False
        assert veh_body["status"] == "PENDING_VERIFICATION"
        vehicle_id = veh_body["vehicle_id"]

        unactive_res = await client.get("/api/v1/drivers/vehicle", headers=drv_headers)
        assert unactive_res.status_code == 404

        # 3. Admin activates & assigns vehicle via fleet API (wired in Admin KYC modal)
        patch_res = await client.patch(
            f"/api/v1/admin/fleet/vehicles/{vehicle_id}",
            headers=admin_headers,
            json={"is_active": True},
        )
        assert patch_res.status_code == 200
        assign_res = await client.post(
            f"/api/v1/admin/fleet/vehicles/{vehicle_id}/assign",
            headers=admin_headers,
            json={"driver_id": drv_prof.id},
        )
        assert assign_res.status_code == 200

        active_veh = await client.get("/api/v1/drivers/vehicle", headers=drv_headers)
        assert active_veh.status_code == 200
        assert active_veh.json()["license_plate"] == plate

        # 4. Customer books CASH ride -> Driver accepts -> Customer gets vehicle plate/model + dest coords
        est = await FareService(db_session).calculate_estimate(cat.id, 28.6139, 77.2090, 28.6300, 77.2200)
        ride_res = await RideService(db_session).create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat.id,
            pickup_address="Connaught Place",
            pickup_latitude=28.6139,
            pickup_longitude=77.2090,
            destination_address="India Gate",
            destination_latitude=28.6300,
            destination_longitude=77.2200,
            estimate_id=est["estimate_id"],
            payment_method="CASH",
        )
        ride_id = ride_res["ride_id"]

        offer = RideAssignment(
            ride_id=ride_id,
            driver_id=drv_prof.id,
            status="OFFERED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        )
        db_session.add(offer)
        await db_session.commit()
        live_locations = LiveLocationService(db=db_session)
        await live_locations.ingest_driver_location(drv_prof.id, 28.6139, 77.2090, accuracy_m=5.0, is_online=True)
        await SmartDispatchService(db_session).accept_offer(drv_user.id, ride_id)

        cust_active = await client.get("/api/v1/rides/active", headers=cust_headers)
        assert cust_active.status_code == 200
        ar = cust_active.json()["active_ride"]
        assert ar["id"] == ride_id
        assert ar["payment_method"] == "CASH"
        assert ar["destination_latitude"] == pytest.approx(28.6300)
        assert ar["destination_longitude"] == pytest.approx(77.2200)
        assert ar["vehicle_plate"] == plate
        assert "Tata Tigor EV" in (ar["vehicle_model"] or "")
        assert ar["driver"]["vehicle_plate"] == plate
        assert ar["start_otp"]

        drv_active = await client.get("/api/v1/rides/active", headers=drv_headers)
        assert drv_active.status_code == 200
        assert "start_otp" not in drv_active.json()["active_ride"]

        # 5. Driver completes ride -> Customer /rides/active returns None, /receipt preserves payment_status + CASH
        arr_res = await client.post(
            f"/api/v1/rides/{ride_id}/arrive",
            headers=drv_headers,
            json={"latitude": 28.6139, "longitude": 77.2090},
        )
        assert arr_res.status_code == 200
        await live_locations.ingest_driver_location(
            drv_prof.id, 28.6139, 77.2090, accuracy_m=5.0, is_online=True, is_busy=True
        )
        start_res = await client.post(
            f"/api/v1/rides/{ride_id}/start",
            headers=drv_headers,
            json={"otp_code": ar["start_otp"]},
        )
        assert start_res.status_code == 200
        assert start_res.json()["status"] == "ARRIVED"
        assert start_res.json()["otp_verified"] is True
        await live_locations.ingest_driver_location(
            drv_prof.id, 28.6149, 77.2090, accuracy_m=5.0, speed_mps=3.0, is_online=True, is_busy=True
        )
        depart_res = await client.post(f"/api/v1/rides/{ride_id}/depart", headers=drv_headers)
        assert depart_res.status_code == 200, depart_res.text
        assert depart_res.json()["status"] == "IN_PROGRESS"
        fin_res = await client.post(
            f"/api/v1/rides/{ride_id}/finish",
            headers=drv_headers,
            json={},
        )
        assert fin_res.status_code == 200

        cust_after = await client.get("/api/v1/rides/active", headers=cust_headers)
        assert cust_after.status_code == 200
        assert cust_after.json()["active_ride"] is None

        receipt_before_cash = await client.get(f"/api/v1/rides/{ride_id}/receipt", headers=cust_headers)
        assert receipt_before_cash.status_code == 200
        rb = receipt_before_cash.json()
        assert rb["ride_id"] == ride_id
        assert rb["payment_method"] == "CASH"
        assert rb["payment_status"] in ("UNPAID", "PENDING", "CREATED")
        assert rb["license_plate"] == plate

        # 6. Driver collects cash -> receipt & payment status show CAPTURED / settled
        cash_res = await client.post(
            "/api/v1/payments/cash-collect",
            headers=drv_headers,
            json={"ride_id": ride_id, "amount_tendered_cents": int(rb["total_amount_rupees"] * 100)},
        )
        assert cash_res.status_code == 200

        pay_status = await client.get(f"/api/v1/payments/ride/{ride_id}/status", headers=cust_headers)
        assert pay_status.status_code == 200
        assert pay_status.json()["settlement_confirmed"] is True
        assert pay_status.json()["payment_method"] == "CASH"

        receipt_after_cash = await client.get(f"/api/v1/rides/{ride_id}/receipt", headers=cust_headers)
        assert receipt_after_cash.status_code == 200
        assert receipt_after_cash.json()["payment_status"] == "CAPTURED"

        # 7. Second ride: no-show emits WebSocket RIDE_CANCELLED broadcast
        est2 = await FareService(db_session).calculate_estimate(cat.id, 28.6139, 77.2090, 28.6300, 77.2200)
        ride2_res = await RideService(db_session).create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat.id,
            pickup_address="Connaught Place",
            pickup_latitude=28.6139,
            pickup_longitude=77.2090,
            destination_address="India Gate",
            destination_latitude=28.6300,
            destination_longitude=77.2200,
            estimate_id=est2["estimate_id"],
            payment_method="CASH",
        )
        ride2_id = ride2_res["ride_id"]
        offer2 = RideAssignment(
            ride_id=ride2_id,
            driver_id=drv_prof.id,
            status="OFFERED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        )
        db_session.add(offer2)
        await db_session.commit()
        await LiveLocationService(db=db_session).ingest_driver_location(drv_prof.id, 28.6139, 77.2090, is_online=True)
        await SmartDispatchService(db_session).accept_offer(drv_user.id, ride2_id)
        arr2 = await client.post(
            f"/api/v1/rides/{ride2_id}/arrive",
            headers=drv_headers,
            json={"latitude": 28.6139, "longitude": 77.2090},
        )
        assert arr2.status_code == 200
        ride2_row = await db_session.get(Ride, ride2_id)
        ride2_row.arrived_at = datetime.now(timezone.utc) - timedelta(minutes=6)
        await db_session.commit()

        broadcasts = []

        async def _capture_broadcast(r_id: str, payload: dict):
            broadcasts.append((r_id, payload))

        monkeypatch.setattr(ws_manager, "broadcast_ride_update", _capture_broadcast)
        await DriverTripOperationsService(db_session).report_no_show(
            ride2_id,
            drv_user.id,
            evidence_note="Passenger unreachable after wait",
        )
        assert any(r_id == ride2_id and p.get("event") == "RIDE_CANCELLED" and p.get("reason") == "NO_SHOW" for r_id, p in broadcasts)


@pytest.mark.asyncio
async def test_e2e_eco_pool_booking_dispatch_driver_occupancy_and_chat(db_session, verified_vehicle_routing):
    uid = uuid.uuid4().hex[:6]

    zone = (
        await db_session.execute(
            select(GeofenceZone).where(
                GeofenceZone.city_code == "MUMBAI",
                GeofenceZone.zone_type == "SERVICE_AREA",
                GeofenceZone.is_active.is_(True),
            )
        )
    ).scalars().first()
    assert zone is not None

    sedan = (
        await db_session.execute(select(VehicleCategory).where(VehicleCategory.code == "SEDAN", VehicleCategory.is_active.is_(True)))
    ).scalars().first()
    assert sedan is not None

    cust_user = User(phone_number=f"+91971{uid}01", full_name="Pool Rider", role="customer", is_active=True, is_verified=True)
    drv_user = User(phone_number=f"+91971{uid}02", full_name="Pool Pilot", role="driver", is_active=True, is_verified=True)
    db_session.add_all([cust_user, drv_user])
    await db_session.flush()

    cust_prof = CustomerProfile(user_id=cust_user.id, preferred_payment_method="CASH")
    drv_prof = DriverProfile(
        id=str(uuid.uuid4()),
        user_id=drv_user.id,
        license_number=f"MH-POOL-{uid}",
        approval_status="APPROVED",
        preferred_vehicle_categories=sedan.id,
    )
    db_session.add_all([cust_prof, drv_prof])
    await db_session.flush()

    db_session.add(DriverServiceAreaAssignment(driver_id=drv_prof.id, service_area_id=zone.id, is_active=True))
    db_session.add(DriverAvailability(driver_id=drv_prof.id, is_online=True, is_busy=False))
    db_session.add(DriverLocation(driver_id=drv_prof.id, latitude=18.9217, longitude=72.8332))

    pool_vehicle = Vehicle(
        category_id=sedan.id,
        make="Tata",
        model="Tigore EV",
        year=2025,
        license_plate=f"MH01P{uid[:4].upper()}",
        rc_number=f"MH01RC{uid[:6].upper()}",
        permit_number=f"MHPERM{uid[:4].upper()}",
        is_active=True,
    )
    db_session.add(pool_vehicle)
    await db_session.flush()
    db_session.add(DriverVehicleAssignment(driver_id=drv_prof.id, vehicle_id=pool_vehicle.id, is_active=True))

    cust_headers = await _create_session_headers(db_session, cust_user)
    drv_headers = await _create_session_headers(db_session, drv_user)
    await db_session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        est_res = await client.post(
            "/api/v1/pools/estimate",
            headers=cust_headers,
            json={
                "category_id": sedan.id,
                "pickup_latitude": 18.9217,
                "pickup_longitude": 72.8332,
                "destination_latitude": 19.0657,
                "destination_longitude": 72.8687,
                "seats_requested": 1,
            },
        )
        assert est_res.status_code == 200
        est_id = est_res.json()["estimate_id"]

        book_res = await client.post(
            "/api/v1/pools/book",
            headers=cust_headers,
            json={
                "category_id": sedan.id,
                "estimate_id": est_id,
                "pickup_address": "Colaba, Mumbai",
                "destination_address": "BKC, Mumbai",
                "pickup_latitude": 18.9217,
                "pickup_longitude": 72.8332,
                "destination_latitude": 19.0657,
                "destination_longitude": 72.8687,
                "seats_reserved": 1,
                "fallback_policy": "CREATE_NEW_POOL",
            },
        )
        assert book_res.status_code == 201
        book_body = book_res.json()
        trip_id = book_body["pooled_trip_id"]
        ride_id = book_body["ride_id"]
        booking_id = book_body["booking_id"]
        assert book_body["id"] == trip_id

        # Customer active pool query (previously crashed with AttributeError 500)
        cust_active_pool = await client.get("/api/v1/pools/active", headers=cust_headers)
        assert cust_active_pool.status_code == 200
        assert cust_active_pool.json()["id"] == trip_id

        # Driver accepts the pooled ride -> SmartDispatchService links PooledTrip.driver_id
        pool_offer = RideAssignment(
            ride_id=ride_id,
            driver_id=drv_prof.id,
            status="OFFERED",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        )
        db_session.add(pool_offer)
        await db_session.commit()
        await LiveLocationService(db=db_session).ingest_driver_location(drv_prof.id, 18.9217, 72.8332, is_online=True)
        await SmartDispatchService(db_session).accept_offer(drv_user.id, ride_id)

        trip_row = await db_session.get(PooledTrip, trip_id)
        assert trip_row is not None
        assert trip_row.driver_id == drv_prof.id

        # Driver active pool & manifest fetch work cleanly
        drv_active_pool = await client.get("/api/v1/pools/active", headers=drv_headers)
        assert drv_active_pool.status_code == 200
        assert drv_active_pool.json()["trip_id"] == trip_id

        drv_manifest = await client.get(f"/api/v1/pools/ride/{ride_id}", headers=drv_headers)
        assert drv_manifest.status_code == 200
        assert drv_manifest.json()["current_occupancy"] == 0

        # Driver marks passenger BOARDED then ALIGHTED
        board_res = await client.post(
            f"/api/v1/pools/bookings/{booking_id}/occupancy",
            headers=drv_headers,
            json={"event_type": "BOARDED"},
        )
        assert board_res.status_code == 200
        assert board_res.json()["current_occupancy"] == 1
        assert board_res.json()["booking_status"] == "BOARDED"

        alight_res = await client.post(
            f"/api/v1/pools/bookings/{booking_id}/occupancy",
            headers=drv_headers,
            json={"event_type": "ALIGHTED"},
        )
        assert alight_res.status_code == 200
        assert alight_res.json()["current_occupancy"] == 0
        assert alight_res.json()["booking_status"] == "COMPLETED"

        # Pool chat POST & GET work end-to-end
        send_chat = await client.post(
            f"/api/v1/pools/{trip_id}/messages",
            headers=cust_headers,
            json={"message": "Standing near gate 2"},
        )
        assert send_chat.status_code == 201

        list_chat = await client.get(f"/api/v1/pools/{trip_id}/messages", headers=drv_headers)
        assert list_chat.status_code == 200
        msgs = list_chat.json()
        assert len(msgs) == 1
        assert msgs[0]["message"] == "Standing near gate 2"
        assert msgs[0]["sender"] in ("Passenger", "You", "Chauffeur")
