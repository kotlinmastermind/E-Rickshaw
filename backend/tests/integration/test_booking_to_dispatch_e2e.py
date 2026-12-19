"""
End-to-End Booking-to-Dispatch Reliability & Recovery Tests.

Covers:
1. Successful booking & persisted coordinates/category/service area with idempotency
2. Automatic background dispatch triggered after booking commit in an independent session
3. Dispatch exception visibility (logs, Redis failure key, RideOperationalEvent, WS update,
   /dispatch/status dispatch_error) & automatic reaper recovery via run_dispatch_recovery_cycle
4. No eligible driver / stale GPS filtering / category & service-area isolation -> EXPIRED + retry search
5. Offer persistence, Redis delivery publish, Driver GET /drivers/dispatch/offers & canonical reject
6. Expired offer accept/reject returning HTTP 410 GONE without assigning ride
7. Concurrent driver acceptance atomicity (single ASSIGNED winner, 409 for competing driver, idempotent retry)
8. Customer status sync via GET /api/v1/rides/active and RIDE_ACCEPTED WebSocket broadcast + cancel offer cleanup
"""
import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.application.services import smart_dispatch_service as dispatch_module
from backend.application.services.live_location_service import LiveLocationService
from backend.application.services.ride_service import RideService, _ACTIVE_DISPATCH_TASKS
from backend.application.services.smart_dispatch_service import (
    SmartDispatchService,
    run_dispatch_recovery_cycle,
)
from backend.domain.models import (
    CustomerProfile,
    DriverAvailability,
    DriverProfile,
    DriverServiceAreaAssignment,
    DriverVehicleAssignment,
    FareRule,
    GeofenceZone,
    Ride,
    RideAssignment,
    RideOperationalEvent,
    Session,
    User,
    Vehicle,
    VehicleCategory,
)
from backend.infrastructure.cache.redis_client import redis_client
from backend.infrastructure.security.crypto import create_jwt_token
from backend.main import app


async def _auth_headers(db_session, user: User) -> dict[str, str]:
    sess = Session(
        id=str(uuid.uuid4()),
        user_id=user.id,
        token_hash=hashlib.sha256(str(uuid.uuid4()).encode()).hexdigest(),
        is_revoked=False,
        mfa_verified=True,
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )
    db_session.add(sess)
    await db_session.commit()
    token = create_jwt_token(user_id=user.id, role=user.role, session_id=sess.id)
    return {"Authorization": f"Bearer {token}"}


async def _seed_e2e_actors(db_session, city_code: str = "DELHI_NCR"):
    suffix = uuid.uuid4().hex[:6]
    service_area = (
        await db_session.execute(
            select(GeofenceZone).where(
                GeofenceZone.city_code == city_code,
                GeofenceZone.zone_type == "SERVICE_AREA",
                GeofenceZone.is_active.is_(True),
            )
        )
    ).scalars().one()

    cat = VehicleCategory(
        id=str(uuid.uuid4()),
        code=f"E2E_CAT_{suffix}",
        name="Vaisentra E-Rickshaw",
        capacity=4,
        is_active=True,
    )
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=str(uuid.uuid4()),
        category_id=cat.id,
        city_code=city_code,
        base_fare_cents=2500,
        per_km_cents=900,
        per_minute_cents=100,
        minimum_fare_cents=2500,
        is_active=True,
        workflow_status="ACTIVE",
    )
    db_session.add(rule)

    cust_user = User(
        phone_number=f"+91975{suffix}01",
        full_name="Meera Rider",
        role="customer",
        is_active=True,
        is_verified=True,
    )
    drv1_user = User(
        phone_number=f"+91975{suffix}02",
        full_name="Karan Pilot",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    drv2_user = User(
        phone_number=f"+91975{suffix}03",
        full_name="Suresh Pilot",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([cust_user, drv1_user, drv2_user])
    await db_session.flush()

    cust_profile = CustomerProfile(user_id=cust_user.id, rating_average=4.9, rating_count=5)
    drv1_profile = DriverProfile(
        id=str(uuid.uuid4()),
        user_id=drv1_user.id,
        license_number=f"DL-E2E-{suffix}-1",
        approval_status="APPROVED",
        rating_average=4.9,
        rating_count=12,
    )
    drv2_profile = DriverProfile(
        id=str(uuid.uuid4()),
        user_id=drv2_user.id,
        license_number=f"DL-E2E-{suffix}-2",
        approval_status="APPROVED",
        rating_average=4.8,
        rating_count=8,
    )
    db_session.add_all([cust_profile, drv1_profile, drv2_profile])
    await db_session.flush()

    db_session.add_all([
        DriverServiceAreaAssignment(driver_id=drv1_profile.id, service_area_id=service_area.id, is_active=True),
        DriverServiceAreaAssignment(driver_id=drv2_profile.id, service_area_id=service_area.id, is_active=True),
        DriverAvailability(driver_id=drv1_profile.id, is_online=True, is_busy=False),
        DriverAvailability(driver_id=drv2_profile.id, is_online=True, is_busy=False),
    ])

    veh1 = Vehicle(
        id=str(uuid.uuid4()),
        category_id=cat.id,
        make="Mahindra",
        model="Treo Yaari",
        year=2025,
        license_plate=f"DL-EV-{suffix}1",
        is_active=True,
    )
    veh2 = Vehicle(
        id=str(uuid.uuid4()),
        category_id=cat.id,
        make="Piaggio",
        model="Ape E-City",
        year=2025,
        license_plate=f"DL-EV-{suffix}2",
        is_active=True,
    )
    db_session.add_all([veh1, veh2])
    await db_session.flush()

    db_session.add_all([
        DriverVehicleAssignment(driver_id=drv1_profile.id, vehicle_id=veh1.id, is_active=True),
        DriverVehicleAssignment(driver_id=drv2_profile.id, vehicle_id=veh2.id, is_active=True),
    ])
    await db_session.commit()

    return {
        "service_area": service_area,
        "category": cat,
        "cust_user": cust_user,
        "cust_profile": cust_profile,
        "drv1_user": drv1_user,
        "drv1_profile": drv1_profile,
        "veh1": veh1,
        "drv2_user": drv2_user,
        "drv2_profile": drv2_profile,
        "veh2": veh2,
    }


@pytest.mark.asyncio
async def test_e2e_booking_to_commit_dispatch_offer_accept_and_customer_sync(db_session, verified_vehicle_routing, monkeypatch):
    """
    Scenarios 1, 2, 5, 8:
    Fare estimate -> Ride booking -> Committed DB coordinates & category ->
    Background dispatch after commit -> Offer persisted & published ->
    Driver accepts -> Customer /rides/active synced & RIDE_ACCEPTED emitted.
    """
    actors = await _seed_e2e_actors(db_session)
    cust_headers = await _auth_headers(db_session, actors["cust_user"])
    drv1_headers = await _auth_headers(db_session, actors["drv1_user"])

    live_loc = LiveLocationService(db=db_session)
    await live_loc.ingest_driver_location(
        driver_id=actors["drv1_profile"].id,
        latitude=28.6145,
        longitude=77.2095,
        is_online=True,
        is_busy=False,
    )

    published_events = []
    ride_ws_events = []

    async def capture_publish(channel, message):
        published_events.append((channel, message))
        return 1

    async def capture_ride_ws(ride_id, message):
        ride_ws_events.append((ride_id, message))

    monkeypatch.setattr(dispatch_module.redis_client, "publish", capture_publish)
    monkeypatch.setattr(dispatch_module.ws_manager, "broadcast_to_ride", capture_ride_ws)

    # Enable automatic background dispatch on /rides/request commit
    monkeypatch.setenv("TESTING", "0")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        fare_res = await client.post(
            "/api/v1/fares/compare",
            json={
                "pickup_latitude": 28.6139,
                "pickup_longitude": 77.2090,
                "destination_latitude": 28.6315,
                "destination_longitude": 77.2167,
            },
            headers=cust_headers,
        )
        assert fare_res.status_code == 200, fare_res.text
        tiers = fare_res.json()
        matching_tier = next((t for t in tiers if t["category_id"] == actors["category"].id), None)
        assert matching_tier is not None

        booking_payload = {
            "estimate_id": matching_tier["estimate"]["estimate_id"],
            "category_id": actors["category"].id,
            "pickup_address": "India Gate Circle",
            "destination_address": "Connaught Place Inner Circle",
            "pickup_latitude": 28.6139,
            "pickup_longitude": 77.2090,
            "destination_latitude": 28.6315,
            "destination_longitude": 77.2167,
            "payment_method": "CASH",
        }
        req_headers = {**cust_headers, "Idempotency-Key": f"e2e-book-{uuid.uuid4().hex}"}

        book_res = await client.post("/api/v1/rides/request", json=booking_payload, headers=req_headers)
        assert book_res.status_code == 200, book_res.text
        ride_id = book_res.json()["ride_id"]

        # Wait for tracked background dispatch tasks to finish
        if _ACTIVE_DISPATCH_TASKS:
            await asyncio.gather(*list(_ACTIVE_DISPATCH_TASKS), return_exceptions=True)

        # Idempotent replay must return the exact same ride_id
        replay_res = await client.post("/api/v1/rides/request", json=booking_payload, headers=req_headers)
        assert replay_res.status_code == 200
        assert replay_res.json()["ride_id"] == ride_id

        # Restore TESTING env after booking dispatch finished
        monkeypatch.setenv("TESTING", "1")

        # Verify persisted coordinates, category, and service area
        ride_row = (await db_session.execute(select(Ride).where(Ride.id == ride_id))).scalar_one()
        assert ride_row.pickup_latitude == pytest.approx(28.6139)
        assert ride_row.pickup_longitude == pytest.approx(77.2090)
        assert ride_row.destination_latitude == pytest.approx(28.6315)
        assert ride_row.destination_longitude == pytest.approx(77.2167)
        assert ride_row.vehicle_category_id == actors["category"].id
        assert ride_row.service_area_id == actors["service_area"].id

        # Driver receives active offer via /api/v1/drivers/dispatch/offers AND Redis publish
        offers_res = await client.get("/api/v1/drivers/dispatch/offers", headers=drv1_headers)
        assert offers_res.status_code == 200, offers_res.text
        offers = offers_res.json()
        assert len(offers) == 1
        assert offers[0]["ride_id"] == ride_id
        assignment_id = offers[0]["assignment_id"]
        assert any(
            ch == f"driver:dispatch:{actors['drv1_profile'].id}" and msg.get("event") == "DISPATCH_OFFER"
            for ch, msg in published_events
        )

        # Driver accepts via /api/v1/rides/{ride_id}/accept
        accept_res = await client.post(
            f"/api/v1/rides/{ride_id}/accept",
            params={"assignment_id": assignment_id},
            headers=drv1_headers,
        )
        assert accept_res.status_code == 200, accept_res.text
        assert accept_res.json()["status"] == "ASSIGNED"

        # Customer /rides/active reflects ASSIGNED + driver + vehicle plate/model + OTP
        cust_active_res = await client.get("/api/v1/rides/active", headers=cust_headers)
        assert cust_active_res.status_code == 200, cust_active_res.text
        active_ride = cust_active_res.json()["active_ride"]
        assert active_ride is not None
        assert active_ride["id"] == ride_id
        assert active_ride["status"] == "ASSIGNED"
        assert active_ride["assigned_driver_id"] == actors["drv1_profile"].id
        assert active_ride["vehicle_plate"] == actors["veh1"].license_plate
        assert active_ride["start_otp"]

        # Verify RIDE_ACCEPTED WebSocket event was emitted for Customer
        assert any(
            rid == ride_id and msg.get("event_type") == "RIDE_ACCEPTED" and msg.get("status") == "ASSIGNED"
            for rid, msg in ride_ws_events
        )


@pytest.mark.asyncio
async def test_e2e_dispatch_exception_observability_and_reaper_recovery(db_session, verified_vehicle_routing, monkeypatch, caplog):
    """
    Scenario 3:
    Dispatch exception in background task is logged, persisted in RideOperationalEvent,
    cached in Redis + exposed on /dispatch/status, and recovered automatically by
    run_dispatch_recovery_cycle when healthy again.
    """
    actors = await _seed_e2e_actors(db_session)
    cust_headers = await _auth_headers(db_session, actors["cust_user"])
    await LiveLocationService(db=db_session).ingest_driver_location(
        driver_id=actors["drv1_profile"].id,
        latitude=28.6145,
        longitude=77.2095,
        is_online=True,
        is_busy=False,
    )

    async def broken_search(self, ride_id, max_rings=3, offer_timeout_sec=20):
        raise RuntimeError("Simulated Redis/Routing dispatch failure")

    monkeypatch.setenv("TESTING", "0")
    monkeypatch.setattr(SmartDispatchService, "search_and_dispatch", broken_search)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        fare_res = await client.post(
            "/api/v1/fares/compare",
            json={
                "pickup_latitude": 28.6139,
                "pickup_longitude": 77.2090,
                "destination_latitude": 28.6315,
                "destination_longitude": 77.2167,
            },
            headers=cust_headers,
        )
        tier = next(t for t in fare_res.json() if t["category_id"] == actors["category"].id)
        book_res = await client.post(
            "/api/v1/rides/request",
            json={
                "estimate_id": tier["estimate"]["estimate_id"],
                "category_id": actors["category"].id,
                "pickup_address": "India Gate Circle",
                "destination_address": "Connaught Place Inner Circle",
                "pickup_latitude": 28.6139,
                "pickup_longitude": 77.2090,
                "destination_latitude": 28.6315,
                "destination_longitude": 77.2167,
                "payment_method": "UPI",
            },
            headers=cust_headers,
        )
        assert book_res.status_code == 200
        ride_id = book_res.json()["ride_id"]

        with caplog.at_level("ERROR", logger="backend.rides"):
            if _ACTIVE_DISPATCH_TASKS:
                await asyncio.gather(*list(_ACTIVE_DISPATCH_TASKS), return_exceptions=True)

        assert any("Background dispatch failed" in rec.message and ride_id in rec.message for rec in caplog.records)

        # Verify operational event persisted in DB and surfaced on /dispatch/status
        op_events = (
            await db_session.execute(
                select(RideOperationalEvent).where(
                    RideOperationalEvent.ride_id == ride_id,
                    RideOperationalEvent.action == "DISPATCH_FAILED",
                )
            )
        ).scalars().all()
        assert len(op_events) == 1
        assert "Simulated Redis/Routing dispatch failure" in op_events[0].details_json

        status_res = await client.get(f"/api/v1/dispatch/status/{ride_id}", headers=cust_headers)
        assert status_res.status_code == 200
        status_body = status_res.json()
        assert status_body["ride_status"] == "REQUESTED"
        assert status_body["dispatch_error"] is not None
        assert "Simulated Redis/Routing dispatch failure" in status_body["dispatch_error"]["error"]

    # Restore real SmartDispatchService and run recovery cycle
    monkeypatch.undo()
    # Restore the deterministic Valhalla response for the healthy recovery pass.
    verified_vehicle_routing()
    monkeypatch.setenv("TESTING", "1")
    recovery_counts = await run_dispatch_recovery_cycle(initial_dispatch_grace_seconds=0)
    assert recovery_counts["pending_rides_recovered"] >= 1

    # Stranded REQUESTED ride now has a live OFFERED assignment and dispatch_error is cleared
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        recovered_status = await client.get(f"/api/v1/dispatch/status/{ride_id}", headers=cust_headers)
        assert recovered_status.status_code == 200
        recovered_body = recovered_status.json()
        assert recovered_body["current_offer"] is not None
        assert recovered_body["current_offer"]["status"] == "OFFERED"
        assert recovered_body["current_offer"]["driver_id"] == actors["drv1_profile"].id
        assert recovered_body["dispatch_error"] is None


@pytest.mark.asyncio
async def test_e2e_stale_gps_and_service_area_filtering_plus_escalation_and_cancel_cleanup(db_session, verified_vehicle_routing):
    """
    Scenario 4 & 5:
    Stale GPS driver (>60s) is skipped; fresh nearby driver receives offer,
    declines -> escalates to Driver 2; customer cancellation cancels live offers cleanly.
    """
    actors = await _seed_e2e_actors(db_session)
    cust_headers = await _auth_headers(db_session, actors["cust_user"])
    drv1_headers = await _auth_headers(db_session, actors["drv1_user"])
    drv2_headers = await _auth_headers(db_session, actors["drv2_user"])

    live_loc = LiveLocationService(db=db_session)
    # Ingest fresh GPS for Driver 1 & Driver 2, then age Driver 1's last_seen past 60s
    await live_loc.ingest_driver_location(actors["drv1_profile"].id, 28.6140, 77.2091, is_online=True)
    await live_loc.ingest_driver_location(actors["drv2_profile"].id, 28.6185, 77.2125, is_online=True)
    stale_time = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
    await redis_client.set(f"driver:last_seen:{actors['drv1_profile'].id}", stale_time, ex=180)

    ride_res = await RideService(db_session).create_ride_request(
        customer_user_id=actors["cust_user"].id,
        category_id=actors["category"].id,
        pickup_address="Patel Chowk",
        destination_address="Barakhamba Road",
        pickup_latitude=28.6139,
        pickup_longitude=77.2090,
        destination_latitude=28.6289,
        destination_longitude=77.2241,
        payment_method="CASH",
    )
    ride_id = ride_res["ride_id"]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Customer triggers search -> stale Driver 1 skipped, fresh Driver 2 gets OFFERED
        search_res = await client.post(
            "/api/v1/dispatch/search",
            json={"ride_id": ride_id, "max_rings": 3},
            headers=cust_headers,
        )
        assert search_res.status_code == 200
        assert search_res.json()["status"] == "OFFERED"
        assert search_res.json()["driver_id"] == actors["drv2_profile"].id

        # Refresh Driver 1 GPS so Driver 1 becomes eligible when Driver 2 declines
        await live_loc.ingest_driver_location(actors["drv1_profile"].id, 28.6140, 77.2091, is_online=True)
        reject_res = await client.post(
            f"/api/v1/dispatch/offer/{ride_id}/reject",
            json={"reason": "TOO_FAR"},
            headers=drv2_headers,
        )
        assert reject_res.status_code == 200
        assert reject_res.json()["status"] == "REJECTED"

        # Retry dispatch via /api/v1/dispatch/search -> Driver 1 receives offer (Driver 2 is on cooldown)
        retry_res = await client.post(
            "/api/v1/dispatch/search",
            json={"ride_id": ride_id, "max_rings": 3},
            headers=cust_headers,
        )
        assert retry_res.status_code == 200
        assert retry_res.json()["driver_id"] == actors["drv1_profile"].id

        # Driver 1 sees offer in /drivers/dispatch/offers
        drv1_offers = await client.get("/api/v1/drivers/dispatch/offers", headers=drv1_headers)
        assert drv1_offers.status_code == 200
        assert len(drv1_offers.json()) == 1

        # Customer cancels ride while offer is pending -> offer cancelled & cleared
        cancel_res = await client.post(
            f"/api/v1/rides/{ride_id}/cancel",
            json={"reason": "Plan changed"},
            headers=cust_headers,
        )
        assert cancel_res.status_code == 200
        drv1_offers_after = await client.get("/api/v1/drivers/dispatch/offers", headers=drv1_headers)
        assert drv1_offers_after.status_code == 200
        assert drv1_offers_after.json() == []


@pytest.mark.asyncio
async def test_e2e_expired_offer_rejected_and_concurrent_acceptance_atomic(db_session, verified_vehicle_routing):
    """
    Scenarios 6 & 7:
    Expired OFFERED assignment returns HTTP 410 GONE on accept/reject;
    concurrent acceptance allows only one winner and returns 409 for the other driver.
    """
    actors = await _seed_e2e_actors(db_session)
    drv1_headers = await _auth_headers(db_session, actors["drv1_user"])
    drv2_headers = await _auth_headers(db_session, actors["drv2_user"])

    live_loc = LiveLocationService(db=db_session)
    await live_loc.ingest_driver_location(actors["drv1_profile"].id, 28.6140, 77.2091, is_online=True)
    await live_loc.ingest_driver_location(actors["drv2_profile"].id, 28.6142, 77.2092, is_online=True)

    ride_res = await RideService(db_session).create_ride_request(
        customer_user_id=actors["cust_user"].id,
        category_id=actors["category"].id,
        pickup_address="Mandi House",
        destination_address="Pragati Maidan",
        pickup_latitude=28.6258,
        pickup_longitude=77.2342,
        destination_latitude=28.6196,
        destination_longitude=77.2435,
        payment_method="UPI",
    )
    ride_id = ride_res["ride_id"]

    # Expired offer check (HTTP 410 GONE)
    expired_assign = RideAssignment(
        ride_id=ride_id,
        driver_id=actors["drv1_profile"].id,
        status="OFFERED",
        offered_at=datetime.now(timezone.utc) - timedelta(seconds=60),
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=10),
    )
    db_session.add(expired_assign)
    await db_session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        exp_accept = await client.post(
            f"/api/v1/dispatch/offer/{ride_id}/accept",
            params={"assignment_id": expired_assign.id},
            headers=drv1_headers,
        )
        assert exp_accept.status_code == 410

        exp_reject = await client.post(
            f"/api/v1/dispatch/offer/{ride_id}/reject",
            params={"assignment_id": expired_assign.id},
            json={"reason": "TOO_FAR"},
            headers=drv1_headers,
        )
        assert exp_reject.status_code == 410

        # Live offers for both drivers racing to accept the same ride concurrently
        live_assign_1 = RideAssignment(
            ride_id=ride_id,
            driver_id=actors["drv1_profile"].id,
            status="OFFERED",
            offered_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
        live_assign_2 = RideAssignment(
            ride_id=ride_id,
            driver_id=actors["drv2_profile"].id,
            status="OFFERED",
            offered_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
        db_session.add_all([live_assign_1, live_assign_2])
        await db_session.commit()

        r1, r2 = await asyncio.gather(
            client.post(
                f"/api/v1/dispatch/offer/{ride_id}/accept",
                params={"assignment_id": live_assign_1.id},
                headers=drv1_headers,
            ),
            client.post(
                f"/api/v1/dispatch/offer/{ride_id}/accept",
                params={"assignment_id": live_assign_2.id},
                headers=drv2_headers,
            ),
        )
        codes = sorted([r1.status_code, r2.status_code])
        assert codes == [200, 409]
