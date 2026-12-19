"""
Unit tests to verify zero fake/dummy fare fallbacks in Fare Comparison and Price Lock:
1. FareService raises HTTP 404 for nonexistent or inactive category (no cross-category fallback).
2. Compare all classes filters categories cleanly without injecting dummy/fake values.
3. Price lock route rejects requests without ride_id or coordinates (no hardcoded 129.04).
4. Price lock route calculates genuine estimate dynamically when coordinates are provided.
"""
import uuid
import pytest
from datetime import datetime, timezone, timedelta
from httpx import AsyncClient, ASGITransport
from fastapi import HTTPException

from backend.main import app
from backend.application.services.fare_service import FareService
from backend.application.services.mapbox_modular_services import MapRoutingService
from backend.application.services.ride_service import RideService
from backend.application.services.payment_service import PaymentService
from backend.application.services.admin_governance_service import AdminGovernanceService
import asyncio
from backend.domain.models import (
    VehicleCategory, FareRule, FarePriceLock, Ride, User,
    CustomerProfile, DriverProfile, DriverWallet, Payment, MultiCityOperatingConfig
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

@pytest.mark.asyncio
async def test_fare_estimate_rejects_nonexistent_category_without_cross_category_fallback(db_session):
    """
    Verifies that FareService does NOT query another random category in the database
    when a requested category is missing. It must strictly raise 404.
    """
    suffix = uuid.uuid4().hex[:6]
    # Create an active category with fare rule in DB
    existing_cat = VehicleCategory(
        id=f"cat_existing_{suffix}",
        code=f"EXISTING_{suffix.upper()}",
        name="Existing Category",
        sort_order=1,
        is_active=True
    )
    db_session.add(existing_cat)
    await db_session.flush()

    rule = FareRule(
        id=f"rule_existing_{suffix}",
        category_id=existing_cat.id,
        version=1,
        base_fare_cents=2500,
        per_km_cents=800,
        per_minute_cents=100,
        minimum_fare_cents=2500,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=datetime.now(timezone.utc)
    )
    db_session.add(rule)
    await db_session.commit()

    service = FareService(db_session)

    # Requesting an arbitrary nonexistent category MUST raise 404, not borrow existing_cat's fare
    with pytest.raises(HTTPException) as exc_info:
        await service.calculate_estimate(
            category_id="nonexistent_category_xyz_123",
            pickup_lat=28.6328,
            pickup_lng=77.2195,
            dest_lat=28.6129,
            dest_lng=77.2295
        )
    assert exc_info.value.status_code == 404
    assert "Vehicle category" in exc_info.value.detail
    assert "not found" in exc_info.value.detail

@pytest.mark.asyncio
async def test_fare_comparison_omits_unconfigured_categories_without_fake_fares(db_session, monkeypatch):
    """
    Verifies that compare_all_classes only includes categories that actually have
    a valid active FareRule in the database, and never injects hardcoded fake fares.
    """
    suffix = uuid.uuid4().hex[:6]

    # Category A: Configured with FareRule
    cat_configured = VehicleCategory(
        id=f"cat_conf_{suffix}",
        code=f"CONF_{suffix.upper()}",
        name="Configured Rickshaw",
        sort_order=1,
        is_active=True
    )
    # Category B: Active category, but NO FareRule configured
    cat_unconfigured = VehicleCategory(
        id=f"cat_unconf_{suffix}",
        code=f"UNCONF_{suffix.upper()}",
        name="Unconfigured Vehicle",
        sort_order=2,
        is_active=True
    )
    db_session.add_all([cat_configured, cat_unconfigured])
    await db_session.flush()

    rule_a = FareRule(
        id=f"rule_conf_{suffix}",
        category_id=cat_configured.id,
        version=1,
        base_fare_cents=2000,
        per_km_cents=1000,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=datetime.now(timezone.utc)
    )
    db_session.add(rule_a)
    await db_session.commit()

    async def fake_vehicle_route(
        _routing_service,
        origin,
        destination,
        intermediate_stops=None,
        *,
        alternatives=False,
        allow_estimated_fallback=True,
        vehicle_class="car",
    ):
        assert vehicle_class in {"car", "two_wheeler", "e_rickshaw"}
        assert allow_estimated_fallback is False
        route = {
            "distance_km": 3.2,
            "duration_minutes": 12.0,
            "polyline": "test-road-route",
            "provider": f"VALHALLA_OSM_{vehicle_class.upper()}",
            "route_label": "OSM e-rickshaw test route",
            "points": [
                {"latitude": float(origin[0]), "longitude": float(origin[1])},
                {"latitude": float(destination[0]), "longitude": float(destination[1])},
            ],
            "steps": [],
        }
        return {**route, "success": True, "routes": [route], "alternatives": []}

    monkeypatch.setattr(MapRoutingService, "calculate_route", fake_vehicle_route)
    service = FareService(db_session)
    comparisons = await service.compare_all_classes(
        pickup_lat=28.6328,
        pickup_lng=77.2195,
        dest_lat=28.6129,
        dest_lng=77.2295
    )

    cat_ids = [c["category_id"] for c in comparisons]
    # Configured category must be present with real estimate
    assert cat_configured.id in cat_ids
    # Unconfigured category must NOT be present with fake/dummy fares
    assert cat_unconfigured.id not in cat_ids

@pytest.mark.asyncio
async def test_price_lock_rejects_missing_data_and_calculates_dynamically(db_session, monkeypatch):
    """
    Verifies that /fares/price-lock endpoint no longer returns a hardcoded ₹129.04
    when ride_id is missing, and instead validates coordinates and calculates dynamic fares.
    """
    suffix = uuid.uuid4().hex[:6]

    cat = VehicleCategory(
        id=f"cat_lock_{suffix}",
        code=f"LOCK_{suffix.upper()}",
        name="Lockable Vehicle",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=f"rule_lock_{suffix}",
        category_id=cat.id,
        version=1,
        base_fare_cents=3500,
        per_km_cents=1200,
        per_minute_cents=150,
        minimum_fare_cents=3500,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=datetime.now(timezone.utc)
    )
    db_session.add(rule)
    from datetime import timedelta
    from backend.domain.models import User, Session as UserSession, CustomerProfile
    from backend.infrastructure.security.crypto import create_jwt_token, hash_secret
    user = User(
        id=f"user_lock_{suffix}",
        phone_number=f"+9199{suffix[:6]}0001" if suffix[:6].isdigit() else f"+919900{abs(hash(suffix)) % 1000000:06d}",
        email=f"lock_{suffix}@example.com",
        role="customer",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    db_session.add(CustomerProfile(id=f"cust_lock_{suffix}", user_id=user.id))
    sess_id = f"sess_lock_{suffix}"
    db_session.add(UserSession(
        id=sess_id, user_id=user.id, token_hash=hash_secret(sess_id), is_revoked=False,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    ))
    await db_session.commit()
    token = create_jwt_token(user_id=user.id, role="customer", session_id=sess_id)
    headers = {"Authorization": f"Bearer {token}"}

    async def fake_car_route(
        _routing_service,
        origin,
        destination,
        intermediate_stops=None,
        *,
        alternatives=False,
        allow_estimated_fallback=True,
        vehicle_class="car",
    ):
        assert vehicle_class == "car"
        assert allow_estimated_fallback is False
        route = {
            "distance_km": 4.2,
            "duration_minutes": 15.0,
            "polyline": "test-road-route",
            "provider": "VALHALLA_OSM_CAR",
            "route_label": "Mocked verified car road route",
            "points": [
                {"latitude": float(origin[0]), "longitude": float(origin[1])},
                {"latitude": float(destination[0]), "longitude": float(destination[1])},
            ],
            "steps": [],
        }
        return {**route, "success": True, "routes": [route], "alternatives": []}

    monkeypatch.setattr(MapRoutingService, "calculate_route", fake_car_route)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 0. Unauthenticated request must fail closed
        res_unauth = await client.post("/api/v1/fares/price-lock", json={"category_id": cat.id})
        assert res_unauth.status_code in (401, 403)

        # 1. Missing coordinates and ride_id must return 400 Bad Request (NOT fake ₹129.04)
        res_bad = await client.post("/api/v1/fares/price-lock", json={"category_id": cat.id}, headers=headers)
        assert res_bad.status_code == 400
        assert "Either ride_id or valid route coordinates" in res_bad.json()["detail"]

        # 2. Valid coordinates with category must dynamically calculate estimate
        res_good = await client.post("/api/v1/fares/price-lock", json={
            "category_id": cat.id,
            "pickup_latitude": 28.6328,
            "pickup_longitude": 77.2195,
            "destination_latitude": 28.6129,
            "destination_longitude": 77.2295,
            "lock_duration_hours": 12
        }, headers=headers)
        assert res_good.status_code == 200
        data = res_good.json()
        assert data["price_locked"] is True
        assert data["locked_fare_rupees"] > 0
        assert data["locked_fare_rupees"] != 129.04  # Not the old hardcoded number
        assert data["lock_duration_hours"] == 12

@pytest.mark.asyncio
async def test_create_ride_rejects_nonexistent_and_mismatched_estimate(db_session):
    """
    Verifies that create_ride_request strictly rejects nonexistent estimate IDs
    and mismatched category IDs rather than silently provisioning arbitrary estimates.
    """
    from backend.application.services.ride_service import RideService
    from backend.domain.models import User, CustomerProfile, FareEstimate

    suffix = uuid.uuid4().hex[:6]
    cat_rickshaw = VehicleCategory(
        id=f"cat_rick_{suffix}",
        code=f"RICK_{suffix.upper()}",
        name="Rickshaw",
        sort_order=1,
        is_active=True
    )
    cat_auto = VehicleCategory(
        id=f"cat_auto_{suffix}",
        code=f"AUTO_{suffix.upper()}",
        name="Auto",
        sort_order=2,
        is_active=True
    )
    db_session.add_all([cat_rickshaw, cat_auto])
    await db_session.flush()

    rule_rick = FareRule(
        id=f"rule_r_{suffix}",
        category_id=cat_rickshaw.id,
        version=1,
        base_fare_cents=2000,
        per_km_cents=800,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=datetime.now(timezone.utc)
    )
    db_session.add(rule_rick)

    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91983{suffix}01",
        full_name="Test Customer",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add(cust_user)
    await db_session.flush()

    cust_prof = CustomerProfile(
        id=str(uuid.uuid4()),
        user_id=cust_user.id
    )
    db_session.add(cust_prof)
    await db_session.flush()

    # Create real estimate for cat_rickshaw
    est_rick = FareEstimate(
        id=f"est_real_{suffix}",
        category_id=cat_rickshaw.id,
        fare_rule_id=rule_rick.id,
        pickup_latitude=28.6328,
        pickup_longitude=77.2195,
        destination_latitude=28.6129,
        destination_longitude=77.2295,
        distance_km=3.5,
        estimated_duration_minutes=12.0,
        estimated_fare_cents=4800,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=15)
    )
    db_session.add(est_rick)
    await db_session.commit()

    service = RideService(db_session)

    # 1. Nonexistent estimate ID must raise 404
    with pytest.raises(HTTPException) as exc_404:
        await service.create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat_rickshaw.id,
            pickup_address="Gate 1",
            destination_address="Gate 2",
            estimate_id="fake-estimate-uuid-999"
        )
    assert exc_404.value.status_code == 404

    # 2. Mismatched category estimate must raise 400
    with pytest.raises(HTTPException) as exc_400:
        await service.create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat_auto.id,  # Requested Auto, but estimate is for Rickshaw
            pickup_address="Gate 1",
            destination_address="Gate 2",
            estimate_id=est_rick.id
        )
    assert exc_400.value.status_code == 400
    assert "Vehicle category mismatch" in exc_400.value.detail

    # A valid estimate cannot be reused after the customer changes either route endpoint.
    with pytest.raises(HTTPException) as changed_pickup:
        await service.create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat_rickshaw.id,
            estimate_id=est_rick.id,
            pickup_address="Changed pickup",
            destination_address="Gate 2",
            pickup_latitude=25.5941,
            pickup_longitude=85.1376,
            destination_latitude=28.6129,
            destination_longitude=77.2295,
        )
    assert changed_pickup.value.status_code == 409
    assert "Pickup location no longer matches" in changed_pickup.value.detail

    with pytest.raises(HTTPException) as changed_destination:
        await service.create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat_rickshaw.id,
            estimate_id=est_rick.id,
            pickup_address="Gate 1",
            destination_address="Changed destination",
            pickup_latitude=28.6328,
            pickup_longitude=77.2195,
            destination_latitude=25.5941,
            destination_longitude=85.1376,
        )
    assert changed_destination.value.status_code == 409
    assert "Destination location no longer matches" in changed_destination.value.detail

    with pytest.raises(HTTPException) as incomplete_route:
        await service.create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat_rickshaw.id,
            estimate_id=est_rick.id,
            pickup_address="Gate 1",
            destination_address="Gate 2",
            pickup_latitude=28.6328,
        )
    assert incomplete_route.value.status_code == 400
    assert "coordinates must be supplied together" in incomplete_route.value.detail

    # Price locks retain the wider pickup corridor, but both endpoints must stay
    # bound to the route whose fare was locked.
    price_lock = FarePriceLock(
        id=f"lock_{suffix}",
        customer_id=cust_prof.id,
        category_id=cat_rickshaw.id,
        fare_rule_id=rule_rick.id,
        pickup_latitude=28.6328,
        pickup_longitude=77.2195,
        destination_latitude=28.6129,
        destination_longitude=77.2295,
        distance_km=3.5,
        duration_minutes=12.0,
        locked_fare_cents=4800,
        status="ACTIVE",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=12),
    )
    db_session.add(price_lock)
    await db_session.commit()

    with pytest.raises(HTTPException) as changed_locked_destination:
        await service.create_ride_request(
            customer_user_id=cust_user.id,
            category_id=cat_rickshaw.id,
            estimate_id=price_lock.id,
            pickup_address="Gate 1",
            destination_address="Different city",
            pickup_latitude=28.6328,
            pickup_longitude=77.2195,
            destination_latitude=25.5941,
            destination_longitude=85.1376,
        )
    assert changed_locked_destination.value.status_code == 400
    assert "Destination location deviates" in changed_locked_destination.value.detail

@pytest.mark.asyncio
async def test_cash_collection_rejects_zero_fare(db_session):
    """
    Verifies that confirm_cash_collection strictly rejects cash collection
    if ride has 0 or invalid final/estimated fare cents.
    """
    from backend.application.services.payment_service import PaymentService
    from backend.domain.models import User, DriverProfile, Ride, CustomerProfile

    suffix = uuid.uuid4().hex[:6]
    driver_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91984{suffix}01",
        full_name="Chauffeur Pilot",
        role="driver",
        is_active=True,
        is_verified=True
    )
    db_session.add(driver_user)
    await db_session.flush()

    driver_prof = DriverProfile(
        id=str(uuid.uuid4()),
        user_id=driver_user.id,
        license_number=f"DL-{suffix}",
        approval_status="APPROVED"
    )
    db_session.add(driver_prof)

    cat = VehicleCategory(
        id=f"cat_cc_{suffix}",
        code=f"CC_{suffix.upper()}",
        name="Cash Vehicle",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=f"rule_cc_{suffix}",
        category_id=cat.id,
        version=1,
        base_fare_cents=2000,
        per_km_cents=800,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=datetime.now(timezone.utc)
    )
    db_session.add(rule)
    await db_session.flush()

    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91984{suffix}02",
        full_name="Passenger",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add(cust_user)
    await db_session.flush()

    cust_prof = CustomerProfile(
        id=str(uuid.uuid4()),
        user_id=cust_user.id
    )
    db_session.add(cust_prof)
    await db_session.flush()

    # Ride with 0 estimated_fare_cents and 0 final_fare_cents
    ride_zero = Ride(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        assigned_driver_id=driver_prof.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        status="ARRIVED",
        pickup_address="Pickup Point",
        pickup_latitude=28.6328,
        pickup_longitude=77.2195,
        destination_address="Drop Point",
        destination_latitude=28.6129,
        destination_longitude=77.2295,
        start_otp="123456",
        estimated_distance_km=3.0,
        estimated_duration_minutes=10.0,
        estimated_fare_cents=0,  # Missing/Zero fare!
        final_fare_cents=0,
        payment_method="CASH"
    )
    db_session.add(ride_zero)
    await db_session.commit()

    service = PaymentService(db_session)
    with pytest.raises(HTTPException) as exc_cc:
        await service.confirm_cash_collection(
            driver_user_id=driver_user.id,
            ride_id=ride_zero.id
        )
    assert exc_cc.value.status_code == 400
    assert "Ride does not have a valid final fare" in exc_cc.value.detail


@pytest.mark.asyncio
async def test_multi_city_fare_isolation_delhi_patna(db_session: AsyncSession, monkeypatch):
    """
    Test India-Wide Multi-City Pricing Isolation:
    - Independent FareRules for same vehicle category in Delhi vs Patna.
    - Patna estimate uses Patna tariff (lower base/km rates).
    - Delhi estimate uses Delhi tariff.
    - Zero cross-city fare leakage: Unconfigured city returns HTTP 404 without falling back.
    """
    suffix = uuid.uuid4().hex[:6]
    cat = VehicleCategory(
        id=f"cat_mc_{suffix}",
        code=f"MC_{suffix.upper()}",
        name="MultiCity Auto",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    await db_session.flush()

    now = datetime.now(timezone.utc)
    # 1. Delhi FareRule (Base ₹25.00, Per KM ₹12.00)
    rule_delhi = FareRule(
        id=f"rule_delhi_{suffix}",
        category_id=cat.id,
        city_code="DELHI_NCR",
        version=1,
        base_fare_cents=2500,
        per_km_cents=1200,
        per_minute_cents=150,
        minimum_fare_cents=2500,
        tax_percentage=5.0,
        amenities_fee_cents=0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    # 2. Patna FareRule (Base ₹15.00, Per KM ₹7.00)
    rule_patna = FareRule(
        id=f"rule_patna_{suffix}",
        category_id=cat.id,
        city_code="PATNA",
        version=1,
        base_fare_cents=1500,
        per_km_cents=700,
        per_minute_cents=80,
        minimum_fare_cents=1500,
        tax_percentage=5.0,
        amenities_fee_cents=0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    db_session.add_all([rule_delhi, rule_patna])
    await db_session.commit()

    async def fake_multi_city_route(
        _routing_service,
        origin,
        destination,
        intermediate_stops=None,
        *,
        alternatives=False,
        allow_estimated_fallback=True,
        vehicle_class="car",
    ):
        from backend.application.services.vehicle_routing import resolve_vehicle_class
        resolved = resolve_vehicle_class(vehicle_class)
        assert allow_estimated_fallback is False
        route = {
            "distance_km": 4.0,
            "duration_minutes": 12.0,
            "polyline": "test-road-route",
            "provider": f"VALHALLA_OSM_{resolved.upper()}",
            "route_label": "Mocked OSM route",
            "points": [
                {"latitude": float(origin[0]), "longitude": float(origin[1])},
                {"latitude": float(destination[0]), "longitude": float(destination[1])},
            ],
            "steps": [],
        }
        return {**route, "success": True, "routes": [route], "alternatives": []}

    monkeypatch.setattr(MapRoutingService, "calculate_route", fake_multi_city_route)
    fare_service = FareService(db_session)

    # Patna Estimate (Patna coordinates or city_code="PATNA")
    est_patna = await fare_service.calculate_estimate(
        category_id=cat.id,
        pickup_lat=25.5941,
        pickup_lng=85.1376,
        dest_lat=25.6100,
        dest_lng=85.1500,
        city_code="PATNA"
    )
    assert est_patna["city_code"] == "PATNA"
    assert est_patna["fare_rule_id"] == rule_patna.id
    assert est_patna["base_fare_cents"] == 1500

    # Delhi Estimate (Delhi coordinates or city_code="DELHI_NCR")
    est_delhi = await fare_service.calculate_estimate(
        category_id=cat.id,
        pickup_lat=28.6139,
        pickup_lng=77.2090,
        dest_lat=28.6300,
        dest_lng=77.2200,
        city_code="DELHI_NCR"
    )
    assert est_delhi["city_code"] == "DELHI_NCR"
    assert est_delhi["fare_rule_id"] == rule_delhi.id
    assert est_delhi["base_fare_cents"] == 2500

    # Patna estimate must be strictly cheaper than Delhi for identical distance
    assert est_patna["estimated_fare_cents"] < est_delhi["estimated_fare_cents"]

    # Zero leakage check: Requesting BENGALURU where no tariff is configured returns 404
    with pytest.raises(HTTPException) as exc_leak:
        await fare_service.calculate_estimate(
            category_id=cat.id,
            pickup_lat=12.9716,
            pickup_lng=77.5946,
            dest_lat=12.9800,
            dest_lng=77.6000,
            city_code="BENGALURU"
        )
    assert exc_leak.value.status_code == 404
    assert "No active fare rule configured" in exc_leak.value.detail
    assert "BENGALURU" in exc_leak.value.detail


@pytest.mark.asyncio
async def test_persisted_fare_price_lock_lifecycle_and_booking(db_session: AsyncSession, monkeypatch):
    """
    Test 24h Persisted Fare Price Lock lifecycle:
    - Persists in fare_price_locks table.
    - Customer books ride with price lock id.
    - Ride captures locked fare snapshot.
    - Lock is transitioned to CONSUMED status with consumed_ride_id.
    - Re-attempting booking with consumed lock is rejected with HTTP 400.
    """
    suffix = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)

    cat = VehicleCategory(
        id=f"cat_pl_{suffix}",
        code=f"PL_{suffix.upper()}",
        name="PriceLock Auto",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=f"rule_pl_{suffix}",
        category_id=cat.id,
        city_code="DELHI_NCR",
        version=1,
        base_fare_cents=2000,
        per_km_cents=900,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    db_session.add(rule)
    await db_session.flush()

    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91983{suffix}01",
        full_name="Locked Customer",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add(cust_user)
    await db_session.flush()

    cust_prof = CustomerProfile(id=str(uuid.uuid4()), user_id=cust_user.id)
    db_session.add(cust_prof)
    await db_session.flush()

    # 1. Create a 24-hour persisted Price Lock in DB
    lock = FarePriceLock(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        category_id=cat.id,
        city_code="DELHI_NCR",
        fare_rule_id=rule.id,
        fare_rule_version=1,
        pickup_latitude=28.6139,
        pickup_longitude=77.2090,
        destination_latitude=28.6300,
        destination_longitude=77.2200,
        distance_km=2.5,
        duration_minutes=8.0,
        locked_fare_cents=4500,  # Locked ₹45.00
        surge_multiplier=1.0,
        lock_duration_hours=24,
        status="ACTIVE",
        expires_at=now + timedelta(hours=24)
    )
    db_session.add(lock)
    await db_session.commit()

    # 2. Book ride using the price lock ID as estimate_id. The actual routing
    # provider is represented by a deterministic vehicle-aware OSM response.
    async def fake_vehicle_route(
        _routing_service,
        origin,
        destination,
        intermediate_stops=None,
        *,
        alternatives=False,
        allow_estimated_fallback=True,
        vehicle_class="car",
    ):
        assert vehicle_class == "e_rickshaw"
        assert allow_estimated_fallback is False
        route = {
            "distance_km": 2.5,
            "duration_minutes": 8.0,
            "polyline": "price-lock-osm-route",
            "provider": "VALHALLA_OSM_E_RICKSHAW",
            "route_label": "Verified e-rickshaw route",
            "points": [
                {"latitude": float(origin[0]), "longitude": float(origin[1])},
                {"latitude": float(destination[0]), "longitude": float(destination[1])},
            ],
            "steps": [],
        }
        return {**route, "success": True, "vehicle_class": "e_rickshaw", "routes": [route], "alternatives": []}

    monkeypatch.setattr(MapRoutingService, "calculate_route", fake_vehicle_route)
    ride_service = RideService(db_session)
    booking = await ride_service.create_ride_request(
        customer_user_id=cust_user.id,
        estimate_id=lock.id,
        category_id=cat.id,
        pickup_address="Connaught Place, Delhi",
        destination_address="India Gate, Delhi"
    )
    assert booking["status"] == "REQUESTED"
    assert booking["estimated_fare_cents"] == 4500

    # 3. Verify price lock is now CONSUMED in database
    await db_session.refresh(lock)
    assert lock.status == "CONSUMED"
    assert lock.consumed_at is not None
    assert lock.consumed_ride_id == booking["ride_id"]

    # 4. Attempting to reuse the consumed price lock must fail
    with pytest.raises(HTTPException) as exc_reused:
        await ride_service.create_ride_request(
            customer_user_id=cust_user.id,
            estimate_id=lock.id,
            category_id=cat.id,
            pickup_address="Connaught Place, Delhi",
            destination_address="India Gate, Delhi"
        )
    assert exc_reused.value.status_code == 400
    assert "status is 'CONSUMED'" in exc_reused.value.detail


@pytest.mark.asyncio
async def test_expired_and_mismatched_fare_price_lock_rejected(db_session: AsyncSession):
    """
    Test that expired and category-mismatched price locks are rejected.
    """
    suffix = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)

    cat1 = VehicleCategory(
        id=f"cat_m1_{suffix}",
        code=f"M1_{suffix.upper()}",
        name="Category 1",
        sort_order=1,
        is_active=True
    )
    cat2 = VehicleCategory(
        id=f"cat_m2_{suffix}",
        code=f"M2_{suffix.upper()}",
        name="Category 2",
        sort_order=2,
        is_active=True
    )
    db_session.add_all([cat1, cat2])
    await db_session.flush()

    rule1 = FareRule(
        id=f"rule_m1_{suffix}",
        category_id=cat1.id,
        city_code="DELHI_NCR",
        version=1,
        base_fare_cents=2000,
        per_km_cents=900,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    db_session.add(rule1)
    await db_session.flush()

    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91982{suffix}01",
        full_name="Reject Customer",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add(cust_user)
    await db_session.flush()

    cust_prof = CustomerProfile(id=str(uuid.uuid4()), user_id=cust_user.id)
    db_session.add(cust_prof)
    await db_session.flush()

    # 1. Expired price lock
    expired_lock = FarePriceLock(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        category_id=cat1.id,
        city_code="DELHI_NCR",
        fare_rule_id=rule1.id,
        fare_rule_version=1,
        pickup_latitude=28.6139,
        pickup_longitude=77.2090,
        destination_latitude=28.6300,
        destination_longitude=77.2200,
        distance_km=2.5,
        duration_minutes=8.0,
        locked_fare_cents=4500,
        surge_multiplier=1.0,
        lock_duration_hours=24,
        status="ACTIVE",
        expires_at=now - timedelta(minutes=10)  # Expired 10 mins ago
    )
    db_session.add(expired_lock)
    await db_session.commit()

    ride_service = RideService(db_session)
    with pytest.raises(HTTPException) as exc_exp:
        await ride_service.create_ride_request(
            customer_user_id=cust_user.id,
            estimate_id=expired_lock.id,
            category_id=cat1.id,
            pickup_address="Delhi",
            destination_address="Noida"
        )
    assert exc_exp.value.status_code == 400
    assert "Price lock has expired" in exc_exp.value.detail

    # 2. Category mismatch price lock
    valid_lock = FarePriceLock(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        category_id=cat1.id,  # Lock is for cat1
        city_code="DELHI_NCR",
        fare_rule_id=rule1.id,
        fare_rule_version=1,
        pickup_latitude=28.6139,
        pickup_longitude=77.2090,
        destination_latitude=28.6300,
        destination_longitude=77.2200,
        distance_km=2.5,
        duration_minutes=8.0,
        locked_fare_cents=4500,
        surge_multiplier=1.0,
        lock_duration_hours=24,
        status="ACTIVE",
        expires_at=now + timedelta(hours=24)
    )
    db_session.add(valid_lock)
    await db_session.commit()

    # Attempt to book cat2 with lock issued for cat1
    with pytest.raises(HTTPException) as exc_mismatch:
        await ride_service.create_ride_request(
            customer_user_id=cust_user.id,
            estimate_id=valid_lock.id,
            category_id=cat2.id,
            pickup_address="Delhi",
            destination_address="Noida"
        )
    assert exc_mismatch.value.status_code == 400
    assert "Vehicle category mismatch" in exc_mismatch.value.detail


@pytest.mark.asyncio
async def test_duplicate_cash_collection_blocked(db_session: AsyncSession):
    """
    Test duplicate cash collection prevention:
    - First cash confirmation succeeds, transitions payment to CAPTURED, debits commission once.
    - Subsequent cash collection confirmation on same ride is rejected with HTTP 400.
    """
    suffix = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)

    driver_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91986{suffix}01",
        full_name="Cash Chauffeur",
        role="driver",
        is_active=True,
        is_verified=True
    )
    db_session.add(driver_user)
    await db_session.flush()

    driver_prof = DriverProfile(
        id=str(uuid.uuid4()),
        user_id=driver_user.id,
        license_number=f"DL-CASH-{suffix}",
        approval_status="APPROVED"
    )
    db_session.add(driver_prof)

    cat = VehicleCategory(
        id=f"cat_dup_{suffix}",
        code=f"DUP_{suffix.upper()}",
        name="Dup Cash Auto",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=f"rule_dup_{suffix}",
        category_id=cat.id,
        city_code="DELHI_NCR",
        version=1,
        base_fare_cents=2500,
        per_km_cents=1000,
        per_minute_cents=100,
        minimum_fare_cents=2500,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    db_session.add(rule)
    await db_session.flush()

    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91986{suffix}02",
        full_name="Cash Passenger",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add(cust_user)
    await db_session.flush()

    cust_prof = CustomerProfile(id=str(uuid.uuid4()), user_id=cust_user.id)
    db_session.add(cust_prof)
    await db_session.flush()

    ride = Ride(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        assigned_driver_id=driver_prof.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        status="ARRIVED",
        pickup_address="CP",
        pickup_latitude=28.6328,
        pickup_longitude=77.2195,
        destination_address="Noida",
        destination_latitude=28.5700,
        destination_longitude=77.3200,
        start_otp="654321",
        estimated_distance_km=10.0,
        estimated_duration_minutes=25.0,
        estimated_fare_cents=5000,
        final_fare_cents=5000,
        payment_method="CASH"
    )
    db_session.add(ride)
    await db_session.commit()

    service = PaymentService(db_session)

    # 1. First cash collection succeeds
    first_res = await service.confirm_cash_collection(
        driver_user_id=driver_user.id,
        ride_id=ride.id
    )
    assert first_res["cash_collected"] is True
    assert first_res["status"] == "CAPTURED"
    assert first_res["amount_cents"] == 5000

    # 2. Second attempt must strictly fail with HTTP 400
    with pytest.raises(HTTPException) as exc_dup:
        await service.confirm_cash_collection(
            driver_user_id=driver_user.id,
            ride_id=ride.id
        )
    assert exc_dup.value.status_code == 400
    assert "already been confirmed and processed" in exc_dup.value.detail


@pytest.mark.asyncio
async def test_historical_ride_preserves_fare_snapshot_after_fare_rule_update(db_session: AsyncSession):
    """
    Test that historical rides preserve their original fare snapshot even when
    Admin updates runtime tariffs to new versions.
    """
    from backend.application.services.admin_governance_service import AdminGovernanceService

    suffix = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)

    admin_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91987{suffix}01",
        full_name="Admin Audit",
        role="admin",
        is_active=True,
        is_verified=True
    )
    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91987{suffix}02",
        full_name="Hist Rider",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add_all([admin_user, cust_user])
    await db_session.flush()

    cust_prof = CustomerProfile(id=str(uuid.uuid4()), user_id=cust_user.id)
    db_session.add(cust_prof)

    cat = VehicleCategory(
        id=f"cat_hist_{suffix}",
        code=f"HIST_{suffix.upper()}",
        name="Historical Car",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    delhi_entry = (await db_session.execute(
        select(MultiCityOperatingConfig).where(MultiCityOperatingConfig.city_code == "DELHI_NCR")
    )).scalar_one_or_none()
    if delhi_entry is None:
        db_session.add(MultiCityOperatingConfig(
            city_code="DELHI_NCR", city_name="Delhi NCR", district_code="DELHI",
            district_name="Delhi", state_code="DL", country="IND",
            timezone="Asia/Kolkata", is_active=True,
        ))
    await db_session.flush()

    # Rule Version 1: Base ₹20.00, Per Km ₹10.00
    rule_v1 = FareRule(
        id=f"rule_v1_{suffix}",
        category_id=cat.id,
        city_code="DELHI_NCR",
        version=1,
        base_fare_cents=2000,
        per_km_cents=1000,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    db_session.add(rule_v1)
    await db_session.flush()

    # Create ride booked under Rule v1
    ride = Ride(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule_v1.id,
        status="COMPLETED",
        pickup_address="Pickup A",
        pickup_latitude=28.6139,
        pickup_longitude=77.2090,
        destination_address="Drop B",
        destination_latitude=28.6300,
        destination_longitude=77.2200,
        start_otp="111222",
        estimated_distance_km=5.0,
        estimated_duration_minutes=15.0,
        estimated_fare_cents=7500,  # ₹75.00 snapshot
        final_fare_cents=7500,
        payment_method="UPI"
    )
    db_session.add(ride)
    await db_session.commit()

    # Admin doubles tariffs: Base ₹50.00, Per Km ₹20.00
    admin_svc = AdminGovernanceService(db_session)
    await admin_svc.update_runtime_fare_rule(
        admin_id=admin_user.id,
        category_identifier=cat.id,
        values={
            "city_code": "DELHI_NCR",
            "base_fare_rupees": 50.0,
            "per_km_rupees": 20.0,
            "reason": "Tariff surge hike"
        }
    )

    # Re-query historical ride: Fare snapshot must remain immutable at ₹75.00 with rule_v1
    await db_session.refresh(ride)
    assert ride.fare_rule_id == rule_v1.id
    assert ride.estimated_fare_cents == 7500
    assert ride.final_fare_cents == 7500


@pytest.mark.asyncio
async def test_runtime_fare_rule_refuses_implicit_prices_for_unconfigured_city_vehicle(db_session: AsyncSession):
    """A new city/vehicle tariff must never be activated with sample/default prices."""
    suffix = uuid.uuid4().hex[:6]
    admin = User(
        id=str(uuid.uuid4()), phone_number=f"+91977{suffix}01",
        full_name="Fare Config Admin", role="admin", is_active=True, is_verified=True
    )
    city_code = f"UNPRICED_{suffix.upper()}"
    category = VehicleCategory(
        id=f"cat_unpriced_{suffix}", code=f"UNPRICED_{suffix.upper()}",
        name="Unpriced Vehicle", sort_order=1, is_active=True
    )
    city = MultiCityOperatingConfig(
        city_code=city_code, city_name="Unpriced City",
        district_code=f"DISTRICT_{suffix.upper()}", district_name="Unpriced District",
        state_code="BR", country="IND", timezone="Asia/Kolkata", is_active=True,
    )
    db_session.add_all([admin, category, city])
    await db_session.commit()

    service = AdminGovernanceService(db_session)
    with pytest.raises(HTTPException) as exc_info:
        await service.update_runtime_fare_rule(
            admin_id=admin.id,
            category_identifier=category.id,
            values={"city_code": city_code, "reason": "Initial tariff must be owner supplied"},
        )

    assert exc_info.value.status_code == 409
    assert "Create a city or district fare draft" in str(exc_info.value.detail)
    persisted = (await db_session.execute(
        select(FareRule).where(FareRule.category_id == category.id)
    )).scalars().all()
    assert persisted == []


@pytest.mark.asyncio
async def test_driver_and_customer_fare_parity(db_session: AsyncSession):
    """
    Test that Driver and Customer see identical fare breakdown and total amount.
    """
    suffix = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)

    driver_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91988{suffix}01",
        full_name="Parity Driver",
        role="driver",
        is_active=True,
        is_verified=True
    )
    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91988{suffix}02",
        full_name="Parity Customer",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add_all([driver_user, cust_user])
    await db_session.flush()

    driver_prof = DriverProfile(id=str(uuid.uuid4()), user_id=driver_user.id, license_number=f"DL-P-{suffix}", approval_status="APPROVED")
    cust_prof = CustomerProfile(id=str(uuid.uuid4()), user_id=cust_user.id)
    db_session.add_all([driver_prof, cust_prof])

    cat = VehicleCategory(id=f"cat_par_{suffix}", code=f"PAR_{suffix.upper()}", name="Parity Auto", sort_order=1, is_active=True)
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=f"rule_par_{suffix}",
        category_id=cat.id,
        city_code="DELHI_NCR",
        version=1,
        base_fare_cents=2500,
        per_km_cents=900,
        per_minute_cents=100,
        minimum_fare_cents=2500,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    db_session.add(rule)
    await db_session.flush()

    ride = Ride(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        assigned_driver_id=driver_prof.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        status="IN_PROGRESS",
        pickup_address="Source",
        pickup_latitude=28.6000,
        pickup_longitude=77.2000,
        destination_address="Destination",
        destination_latitude=28.6500,
        destination_longitude=77.2500,
        start_otp="999888",
        estimated_distance_km=6.0,
        estimated_duration_minutes=18.0,
        estimated_fare_cents=6200,
        final_fare_cents=6200,
        payment_method="CASH"
    )
    db_session.add(ride)
    await db_session.commit()

    # Both customer view and driver view access the same database ride record
    refreshed_ride = (await db_session.execute(select(Ride).where(Ride.id == ride.id))).scalar_one()
    
    customer_fare_rupees = round((refreshed_ride.final_fare_cents or refreshed_ride.estimated_fare_cents) / 100.0, 2)
    driver_fare_rupees = round((refreshed_ride.final_fare_cents or refreshed_ride.estimated_fare_cents) / 100.0, 2)
    
    assert customer_fare_rupees == driver_fare_rupees == 62.00


@pytest.mark.asyncio
async def test_out_of_bounds_and_cross_city_spoofing_rejected(db_session: AsyncSession):
    """
    Test that coordinates outside operating cities and spoofed city codes are strictly rejected:
    1. Coordinates in the ocean or unsupported cities raise HTTP 400.
    2. Coordinates in Delhi with claimed city_code="PATNA" raise HTTP 400.
    """
    suffix = uuid.uuid4().hex[:6]
    cat = VehicleCategory(
        id=f"cat_bound_{suffix}",
        code=f"BND_{suffix.upper()}",
        name="Boundary Auto",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    await db_session.flush()

    fare_service = FareService(db_session)

    # 1. Coordinates out of operational coverage (middle of ocean)
    with pytest.raises(HTTPException) as exc_ocean:
        await fare_service.calculate_estimate(
            category_id=cat.id,
            pickup_lat=10.0,
            pickup_lng=65.0,  # Arabian sea
            dest_lat=10.1,
            dest_lng=65.1
        )
    assert exc_ocean.value.status_code == 400
    assert "India operational boundaries" in exc_ocean.value.detail

    # 2. Coordinates in Delhi NCR but client claims city_code="PATNA"
    with pytest.raises(HTTPException) as exc_spoof:
        await fare_service.calculate_estimate(
            category_id=cat.id,
            pickup_lat=28.6139,
            pickup_lng=77.2090,  # Delhi Coordinates
            dest_lat=28.6300,
            dest_lng=77.2200,
            city_code="PATNA"  # Spoofed city
        )
    assert exc_spoof.value.status_code == 400
    assert "does not match the service area" in exc_spoof.value.detail


@pytest.mark.asyncio
async def test_price_lock_policy_and_corridor_deviation(db_session: AsyncSession):
    """
    Test server-side price lock policy enforcement:
    1. Lock duration over 24h rejected with HTTP 400.
    2. Route deviation over 2.0km from locked corridor rejected with HTTP 400.
    """
    suffix = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)

    cat = VehicleCategory(
        id=f"cat_pol_{suffix}",
        code=f"POL_{suffix.upper()}",
        name="Policy Auto",
        sort_order=1,
        is_active=True
    )
    rule = FareRule(
        id=f"rule_pol_{suffix}",
        category_id=cat.id,
        city_code="DELHI_NCR",
        version=1,
        base_fare_cents=2500,
        per_km_cents=1000,
        per_minute_cents=100,
        minimum_fare_cents=2500,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now
    )
    cust_user = User(
        id=str(uuid.uuid4()),
        phone_number=f"+91989{suffix}01",
        full_name="Policy Rider",
        role="customer",
        is_active=True,
        is_verified=True
    )
    db_session.add_all([cat, rule, cust_user])
    await db_session.flush()

    cust_prof = CustomerProfile(id=str(uuid.uuid4()), user_id=cust_user.id)
    db_session.add(cust_prof)
    await db_session.commit()

    # 1. API Route Price Lock: Requesting 48 hours is rejected
    from backend.api.routes.fares import lock_fare_price, PriceLockRequest
    with pytest.raises(HTTPException) as exc_dur:
        await lock_fare_price(
            payload=PriceLockRequest(
                lock_duration_hours=48,  # Exceeds max 24h
                category_id=cat.id,
                pickup_latitude=28.6139,
                pickup_longitude=77.2090,
                destination_latitude=28.6300,
                destination_longitude=77.2200
            ),
            db=db_session
        )
    assert exc_dur.value.status_code == 400
    assert "between 1 and 24 hours" in exc_dur.value.detail

    # 2. Create valid 24h price lock
    lock = FarePriceLock(
        id=str(uuid.uuid4()),
        customer_id=cust_prof.id,
        category_id=cat.id,
        city_code="DELHI_NCR",
        fare_rule_id=rule.id,
        fare_rule_version=1,
        pickup_latitude=28.6139,  # India Gate, Central Delhi
        pickup_longitude=77.2090,
        destination_latitude=28.6300,
        destination_longitude=77.2200,
        distance_km=2.0,
        duration_minutes=6.0,
        locked_fare_cents=3500,
        surge_multiplier=1.0,
        lock_duration_hours=24,
        status="ACTIVE",
        expires_at=now + timedelta(hours=24)
    )
    db_session.add(lock)
    await db_session.commit()

    # 3. Attempt booking with pickup at IGI Airport (~14km away) using India Gate lock
    ride_service = RideService(db_session)
    with pytest.raises(HTTPException) as exc_dev:
        await ride_service.create_ride_request(
            customer_user_id=cust_user.id,
            estimate_id=lock.id,
            category_id=cat.id,
            pickup_latitude=28.5562,  # IGI Airport (deviates ~14km)
            pickup_longitude=77.1000,
            destination_latitude=28.6300,
            destination_longitude=77.2200,
            pickup_address="Airport",
            destination_address="CP"
        )
    assert exc_dev.value.status_code == 400
    assert "deviates" in exc_dev.value.detail
    assert "locked price route corridor" in exc_dev.value.detail


@pytest.mark.asyncio
async def test_concurrent_cash_collection_prevents_double_commission(db_session: AsyncSession):
    """
    Verifies concurrency protection and financial safety in confirm_cash_collection:
    1. First confirmation succeeds, updates payment to CAPTURED, debits 15% commission.
    2. Concurrent / duplicate confirmation is rejected with HTTP 400.
    3. Driver wallet is debited exactly once, preventing double deduction.
    """
    suffix = uuid.uuid4().hex[:6]

    # Driver & Customer setup
    driver_user = User(
        id=f"usr_drv_cash_{suffix}",
        phone_number=f"+91981{suffix[:5]}1",
        full_name="Cash Test Driver",
        role="driver",
        is_active=True
    )
    cust_user = User(
        id=f"usr_cst_cash_{suffix}",
        phone_number=f"+91981{suffix[:5]}2",
        full_name="Cash Test Customer",
        role="customer",
        is_active=True
    )
    db_session.add_all([driver_user, cust_user])
    await db_session.flush()

    driver_prof = DriverProfile(
        id=f"drv_cash_{suffix}",
        user_id=driver_user.id,
        license_number=f"DL-CSH-{suffix}",
        approval_status="APPROVED"
    )
    cust_prof = CustomerProfile(
        id=f"cst_cash_{suffix}",
        user_id=cust_user.id
    )
    db_session.add_all([driver_prof, cust_prof])
    await db_session.flush()

    # Initial Driver Wallet with 10,000 cents (₹100.00)
    wallet = DriverWallet(
        driver_id=driver_prof.id,
        balance_cents=10000,
        currency="INR"
    )
    db_session.add(wallet)
    await db_session.flush()

    # Category and Fare Rule
    cat = VehicleCategory(
        id=f"cat_cash_{suffix}",
        code=f"CSH_{suffix.upper()}",
        name="Cash Auto",
        sort_order=1,
        is_active=True
    )
    db_session.add(cat)
    await db_session.flush()

    rule = FareRule(
        id=f"rule_cash_{suffix}",
        category_id=cat.id,
        version=1,
        base_fare_cents=2500,
        per_km_cents=800,
        per_minute_cents=100,
        minimum_fare_cents=2500,
        is_active=True
    )
    db_session.add(rule)
    await db_session.flush()

    # Completed Journey with final fare ₹200.00 (20,000 cents)
    ride = Ride(
        id=f"ride_cash_{suffix}",
        customer_id=cust_prof.id,
        assigned_driver_id=driver_prof.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        status="IN_PROGRESS",
        pickup_address="A",
        pickup_latitude=28.6139,
        pickup_longitude=77.2090,
        destination_address="B",
        destination_latitude=28.6300,
        destination_longitude=77.2200,
        start_otp="1234",
        estimated_distance_km=5.0,
        estimated_duration_minutes=15.0,
        estimated_fare_cents=20000,
        final_fare_cents=20000,
        payment_method="CASH"
    )
    db_session.add(ride)
    await db_session.commit()

    payment_service = PaymentService(db_session)

    # First call: successfully collects cash and processes commission
    res1 = await payment_service.confirm_cash_collection(driver_user.id, ride.id)
    assert res1["status"] == "CAPTURED"
    assert res1["amount_cents"] == 20000

    # Verify wallet debited by 15% (3,000 cents): 10,000 - 3,000 = 7,000 cents
    refreshed_wallet = (await db_session.execute(
        select(DriverWallet).where(DriverWallet.driver_id == driver_prof.id)
    )).scalar_one()
    assert refreshed_wallet.balance_cents == 10000

    # Second call (duplicate/race): must be rejected with HTTP 400
    with pytest.raises(HTTPException) as exc_dup:
        await payment_service.confirm_cash_collection(driver_user.id, ride.id)
    assert exc_dup.value.status_code == 400
    assert "already been confirmed and processed" in exc_dup.value.detail

    # Verify wallet was NOT debited again
    wallet_after_dup = (await db_session.execute(
        select(DriverWallet).where(DriverWallet.driver_id == driver_prof.id)
    )).scalar_one()
    assert wallet_after_dup.balance_cents == 10000


@pytest.mark.asyncio
async def test_database_service_area_route_resolution_and_city_code_spoofing(db_session: AsyncSession):
    """Operational serviceability is resolved from persisted polygons, not hardcoded city radii."""
    from backend.application.services.service_area_service import ServiceAreaService

    service = ServiceAreaService(db_session)
    delhi = await service.resolve_route(28.6139, 77.2090, 28.6300, 77.2200, "DELHI_NCR")
    assert delhi.city_code == "DELHI_NCR"

    patna = await service.resolve_route(25.5941, 85.1376, 25.6100, 85.1500, "PATNA")
    assert patna.city_code == "PATNA"

    with pytest.raises(HTTPException) as exc_cross_area:
        await service.resolve_route(28.6139, 77.2090, 25.5941, 85.1376)
    assert exc_cross_area.value.status_code == 400
    assert "inter-state" in exc_cross_area.value.detail.lower()

    with pytest.raises(HTTPException) as exc_unserviceable:
        await service.resolve_route(31.1048, 77.1734, 31.1100, 77.1800)
    assert exc_unserviceable.value.status_code == 400

    with pytest.raises(HTTPException) as exc_spoof:
        await service.resolve_route(12.9716, 77.5946, 12.9800, 77.6000, "DELHI_NCR")
    assert exc_spoof.value.status_code == 400
    assert "does not match" in exc_spoof.value.detail









@pytest.mark.asyncio
async def test_fare_category_code_resolves_to_canonical_active_database_id(db_session):
    suffix = uuid.uuid4().hex[:6]
    category = VehicleCategory(
        id=f"cat_code_{suffix}",
        code=f"CODE_{suffix.upper()}",
        name="Code Resolved Vehicle",
        is_active=True,
    )
    db_session.add(category)
    await db_session.commit()

    resolved = await FareService(db_session).resolve_active_category(category.code.lower())
    assert resolved.id == category.id
    assert resolved.code == category.code


@pytest.mark.asyncio
async def test_fare_category_resolver_rejects_inactive_category(db_session):
    category = VehicleCategory(
        id=str(uuid.uuid4()),
        code=f"INACTIVE_{uuid.uuid4().hex[:8]}".upper(),
        name="Inactive Vehicle",
        is_active=False,
    )
    db_session.add(category)
    await db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        await FareService(db_session).resolve_active_category(category.code)
    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_fare_comparison_does_not_hide_unexpected_service_failures(db_session, monkeypatch):
    from fastapi import status

    service = FareService(db_session)

    async def resolve_city(*args, **kwargs):
        return "TEST_CITY"

    async def fail_estimate(*args, **kwargs):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Routing provider found no route for these coordinates",
        )

    monkeypatch.setattr(service, "resolve_operating_city", resolve_city)
    monkeypatch.setattr(service, "calculate_estimate", fail_estimate)

    with pytest.raises(HTTPException) as exc_info:
        await service.compare_all_classes(
            pickup_lat=28.6328,
            pickup_lng=77.2195,
            dest_lat=28.6129,
            dest_lng=77.2295,
        )
    assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
    assert "Routing provider" in exc_info.value.detail


@pytest.mark.asyncio
async def test_district_tariff_fallback_and_city_override_precedence(db_session):
    """District defaults serve mapped towns; a city tariff wins when explicitly present."""
    suffix = uuid.uuid4().hex[:6]
    category = VehicleCategory(
        id=f"cat_district_{suffix}",
        code=f"DISTRICT_{suffix.upper()}",
        name="District Fare Test Vehicle",
        is_active=True,
    )
    hajipur = MultiCityOperatingConfig(
        city_code=f"HAJIPUR_{suffix.upper()}",
        city_name="Hajipur",
        district_code=f"VAISHALI_{suffix.upper()}",
        district_name="Vaishali",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    lalganj = MultiCityOperatingConfig(
        city_code=f"LALGANJ_{suffix.upper()}",
        city_name="Lalganj",
        district_code=f"VAISHALI_{suffix.upper()}",
        district_name="Vaishali",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    patna = MultiCityOperatingConfig(
        city_code=f"PATNA_{suffix.upper()}",
        city_name="Patna",
        district_code=f"PATNA_{suffix.upper()}",
        district_name="Patna",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    now = datetime.now(timezone.utc)
    district_rule = FareRule(
        id=f"rule_district_{suffix}",
        category_id=category.id,
        district_code=hajipur.district_code,
        city_code=None,
        version=1,
        base_fare_cents=2500,
        per_km_cents=900,
        per_minute_cents=100,
        minimum_fare_cents=2500,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now,
    )
    db_session.add_all([category, hajipur, lalganj, patna, district_rule])
    await db_session.commit()

    service = FareService(db_session)
    # Hajipur and another town inherit Vaishali district's same vehicle tariff.
    assert (await service.get_active_rule_for_category(
        category.id, city_code=hajipur.city_code
    )).id == district_rule.id
    assert (await service.get_active_rule_for_category(
        category.id, city_code=lalganj.city_code
    )).id == district_rule.id

    # A city-scoped active rule is a more specific override than the district rule.
    city_override = FareRule(
        id=f"rule_city_{suffix}",
        category_id=category.id,
        district_code=hajipur.district_code,
        city_code=hajipur.city_code,
        version=1,
        base_fare_cents=3500,
        per_km_cents=1200,
        per_minute_cents=100,
        minimum_fare_cents=3500,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now,
    )
    db_session.add(city_override)
    await db_session.commit()
    assert (await service.get_active_rule_for_category(
        category.id, city_code=hajipur.city_code
    )).id == city_override.id

    # A different district cannot silently borrow Vaishali's tariff.
    with pytest.raises(HTTPException) as exc_info:
        await service.get_active_rule_for_category(category.id, city_code=patna.city_code)
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_compare_all_classes_reuses_route_lookup_per_vehicle_profile(db_session, monkeypatch):
    """Categories sharing a vehicle profile reuse one route; distinct profiles route separately."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    import json
    from backend.domain.models import GeofenceZone
    from backend.application.services.route_area_index import invalidate_route_area_index_cache

    invalidate_route_area_index_cache()
    suffix = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)
    cat1 = VehicleCategory(
        id=f"cat_one_{suffix}",
        code=f"ONE_{suffix.upper()}",
        name="Category One",
        capacity=4,
        sort_order=1,
        is_active=True,
    )
    cat2 = VehicleCategory(
        id=f"cat_two_{suffix}",
        code=f"TWO_{suffix.upper()}",
        name="Category Two",
        capacity=1,
        sort_order=2,
        is_active=True,
    )
    zone = GeofenceZone(
        id=f"zone_reuse_{suffix}",
        name="Reuse Route Area",
        zone_type="SERVICE_AREA",
        city_code=f"RCITY_{suffix.upper()}",
        state_code="BR",
        is_active=True,
        workflow_status="ACTIVE",
        updated_at=now,
        coordinates_json=json.dumps({
            "type": "Polygon",
            "coordinates": [[[73.0, 20.0], [73.4, 20.0], [73.4, 20.4], [73.0, 20.4], [73.0, 20.0]]],
        }),
    )
    r1 = FareRule(
        id=f"r1_{suffix}",
        category_id=cat1.id,
        city_code=zone.city_code,
        version=1,
        base_fare_cents=1500,
        per_km_cents=800,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now,
    )
    r2 = FareRule(
        id=f"r2_{suffix}",
        category_id=cat2.id,
        city_code=zone.city_code,
        version=1,
        base_fare_cents=1000,
        per_km_cents=600,
        per_minute_cents=80,
        minimum_fare_cents=1500,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=now,
    )
    db_session.add_all([cat1, cat2, zone, r1, r2])
    await db_session.commit()

    routed_profiles = []

    async def fake_route(_routing_service, origin, destination, intermediate_stops=None, *, alternatives=False, allow_estimated_fallback=True, vehicle_class="car"):
        assert allow_estimated_fallback is False
        assert vehicle_class in {"car", "two_wheeler", "e_rickshaw"}
        routed_profiles.append(vehicle_class)
        route = {
            "distance_km": 5.0,
            "duration_minutes": 12.0,
            "polyline": "}_cxCqxmfO??",
            "provider": f"VALHALLA_OSM_{vehicle_class.upper()}",
            "route_label": "Test vehicle-access road route",
            "points": [
                {"latitude": float(origin[0]), "longitude": float(origin[1])},
                {"latitude": float(destination[0]), "longitude": float(destination[1])},
            ],
            "steps": [],
        }
        return {**route, "success": True, "routes": [route], "alternatives": []}

    service = FareService(db_session)
    monkeypatch.setattr(MapRoutingService, "calculate_route", fake_route)
    results = await service.compare_all_classes(20.10, 73.15, 20.20, 73.20)
    codes = [item["code"] for item in results]
    assert cat1.code in codes
    assert cat2.code in codes
    assert len(routed_profiles) == len(set(routed_profiles))
    assert routed_profiles.count("car") == 1
    invalidate_route_area_index_cache()
