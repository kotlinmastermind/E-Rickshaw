import json
import pytest
from backend.application.services.mapbox_modular_services import MapRoutingService
import asyncio
import uuid
from datetime import datetime, timezone, timedelta
from backend.application.services.pool_service import PoolService
from backend.domain.models import (
    PooledTrip, PooledBooking, PooledTripStop, FareRule, FareEstimate,
    VehicleCategory, User, CustomerProfile,
)
from backend.infrastructure.database.session import async_session_maker


@pytest.fixture(autouse=True)
def mock_vehicle_aware_road_routing(monkeypatch):
    async def fake_route(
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
        points = [
            {"latitude": float(origin[0]), "longitude": float(origin[1])},
            {"latitude": float(destination[0]), "longitude": float(destination[1])},
        ]
        route = {
            "distance_km": 14.5,
            "duration_minutes": 32.0,
            "polyline": "shared-test-route",
            "provider": f"VALHALLA_OSM_{resolved.upper()}",
            "route_label": f"Shared {resolved} route",
            "points": points,
            "steps": [],
        }
        return {**route, "success": True, "routes": [route], "alternatives": []}

    monkeypatch.setattr(MapRoutingService, "calculate_route", fake_route)



async def _get_mumbai_multi_seat_category_id(session) -> str:
    """Return the explicitly seeded Sedan category used by these Mumbai pooling tests."""
    category = (
        await session.execute(
            VehicleCategory.__table__.select().where(
                VehicleCategory.code == "SEDAN",
                VehicleCategory.is_active == True,
            )
        )
    ).first()
    assert category is not None, "Expected active SEDAN test category"
    fare_rule = (
        await session.execute(
            FareRule.__table__.select().where(
                FareRule.category_id == category.id,
                FareRule.city_code == "MUMBAI",
                FareRule.is_active == True,
            )
        )
    ).first()
    assert fare_rule is not None, "Expected active Mumbai fare rule for SEDAN"
    return category.id

@pytest.mark.asyncio
async def test_shared_fare_estimate_and_savings_calculation():
    async with async_session_maker() as session:
        service = PoolService(session)
        cat_id = await _get_mumbai_multi_seat_category_id(session)

        # Calculate shared estimate for 1 seat
        est_1 = await service.calculate_shared_fare_estimate(
            category_id=cat_id,
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_lat=19.0657, dest_lng=72.8687,
            seats_requested=1
        )
        assert est_1["is_shared"] is True
        assert est_1["seats_requested"] == 1
        assert est_1["shared_fare_cents"] < est_1["solo_fare_cents"]
        assert est_1["savings_cents"] > 0
        assert est_1["shared_discount_percentage"] == 25.0
        assert est_1["fare_allocation"]["route_fare_breakdown"]["calculation_model"] == "DISTRICT_ROUTE_SEGMENTS_V1"
        assert est_1["fare_allocation"]["route_fare_breakdown"]["shared_fare_cents"] == est_1["shared_fare_cents"]
        stored_estimate = await session.get(FareEstimate, est_1["estimate_id"])
        assert stored_estimate is not None
        assert stored_estimate.estimated_fare_cents == est_1["shared_fare_cents"]
        assert '"seats_requested":1' in stored_estimate.route_fare_breakdown_json

        # Calculate shared estimate for 2 seats
        est_2 = await service.calculate_shared_fare_estimate(
            category_id=cat_id,
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_lat=19.0657, dest_lng=72.8687,
            seats_requested=2
        )
        assert est_2["seats_requested"] == 2
        assert est_2["shared_fare_cents"] > est_1["shared_fare_cents"]

@pytest.mark.asyncio
async def test_atomic_seat_reservation_and_overbooking_prevention():
    async with async_session_maker() as session:
        service = PoolService(session)
        cat_id = await _get_mumbai_multi_seat_category_id(session)

        # Create test customer
        cust_user = User(
            phone_number=f"+9198{uuid.uuid4().int % 100000000:08d}",
            role="customer",
            full_name="Pool Test Passenger 1"
        )
        session.add(cust_user)
        await session.flush()
        cust_profile = CustomerProfile(user_id=cust_user.id)
        session.add(cust_profile)
        await session.commit()

        # Generate estimate
        est = await service.calculate_shared_fare_estimate(
            category_id=cat_id,
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_lat=19.0657, dest_lng=72.8687,
            seats_requested=3
        )

        # Book 3 seats in a new pool (capacity = 4)
        booking1 = await service.book_shared_ride(
            customer_user_id=cust_user.id,
            category_id=cat_id,
            estimate_id=est["estimate_id"],
            pickup_address="Apollo Bunder, Colaba",
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_address="BKC G Block, Mumbai",
            dest_lat=19.0657, dest_lng=72.8687,
            seats_reserved=3,
            fallback_policy="CREATE_NEW_POOL"
        )
        assert booking1["seats_reserved"] == 3
        from backend.domain.models import Ride
        shared_ride = await session.get(Ride, booking1["ride_id"])
        shared_trip = await session.get(PooledTrip, booking1["pooled_trip_id"])
        assert shared_ride.service_area_id is not None
        assert shared_trip.service_area_id == shared_ride.service_area_id
        assert json.loads(shared_ride.route_fare_breakdown_json)["calculation_model"] == "DISTRICT_ROUTE_SEGMENTS_V1"
        booked_route_snapshot = shared_ride.route_fare_breakdown_json
        pickup_rule = await session.get(FareRule, shared_ride.fare_rule_id)
        pickup_rule.per_km_cents += 100
        await session.commit()
        await session.refresh(shared_ride)
        assert shared_ride.route_fare_breakdown_json == booked_route_snapshot
        assert booking1["total_trip_reserved_seats"] == 3
        pool_id = booking1["pooled_trip_id"]

        # Attempt to book 2 more seats in the same pool (3 + 2 = 5 > max 4 seats) with FAIL fallback
        est_fail = await service.calculate_shared_fare_estimate(
            category_id=cat_id,
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_lat=19.0657, dest_lng=72.8687,
            seats_requested=2
        )
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            await service.book_shared_ride(
                customer_user_id=cust_user.id,
                category_id=cat_id,
                estimate_id=est_fail["estimate_id"],
                pickup_address="Apollo Bunder, Colaba",
                pickup_lat=18.9217, pickup_lng=72.8332,
                dest_address="BKC G Block, Mumbai",
                dest_lat=19.0657, dest_lng=72.8687,
                seats_reserved=2,
                target_pooled_trip_id=pool_id,
                fallback_policy="FAIL"
            )
        assert exc_info.value.status_code == 409
        assert "capacity is fully booked" in exc_info.value.detail or "Capacity exceeded" in exc_info.value.detail or "seat requirements" in exc_info.value.detail

@pytest.mark.asyncio
async def test_route_matching_detour_and_rejection_reasons():
    async with async_session_maker() as session:
        service = PoolService(session)
        cat_id = await _get_mumbai_multi_seat_category_id(session)

        # Match routes with a strict 1.0 km detour limit
        matches = await service.find_route_matches(
            category_id=cat_id,
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_lat=19.0657, dest_lng=72.8687,
            seats_requested=1,
            max_detour_km=1.0
        )
        assert "matches_found" in matches
        assert "candidates" in matches
        assert "rejections_evaluated" in matches
        assert isinstance(matches["rejection_reasons"], list)

@pytest.mark.asyncio
async def test_conservation_of_monetary_totals_in_fare_split():
    async with async_session_maker() as session:
        service = PoolService(session)
        cat_id = await _get_mumbai_multi_seat_category_id(session)

        # Create passenger
        user = User(phone_number=f"+9198{uuid.uuid4().int % 100000000:08d}", role="customer")
        session.add(user)
        await session.flush()
        cust = CustomerProfile(user_id=user.id)
        session.add(cust)
        await session.commit()

        est = await service.calculate_shared_fare_estimate(
            category_id=cat_id,
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_lat=19.0657, dest_lng=72.8687,
            seats_requested=2
        )

        booking = await service.book_shared_ride(
            customer_user_id=user.id,
            category_id=cat_id,
            estimate_id=est["estimate_id"],
            pickup_address="Apollo Bunder",
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_address="BKC G Block",
            dest_lat=19.0657, dest_lng=72.8687,
            seats_reserved=2,
            fallback_policy="CREATE_NEW_POOL"
        )

        # Invariant: allocated fare == driver earnings + platform commission (exact integer cents)
        allocated = booking["allocated_fare_cents"]
        driver = booking["driver_earnings_cents"]
        commission = booking["platform_commission_cents"]
        assert allocated == driver + commission
        assert allocated > 0
        assert driver > 0
        assert commission > 0

        # Query pooled trip details and verify conservation
        trip_details = await service.get_pooled_trip_details(booking["pooled_trip_id"])
        fin = trip_details["financial_summary"]
        assert fin["conservation_verified"] is True
        assert fin["total_fare_cents"] == fin["total_driver_earnings_cents"] + fin["total_platform_commission_cents"]

@pytest.mark.asyncio
async def test_passenger_occupancy_lifecycle_state_machine():
    async with async_session_maker() as session:
        service = PoolService(session)
        cat_id = await _get_mumbai_multi_seat_category_id(session)

        import uuid
        user = User(phone_number=f"+9198{uuid.uuid4().int % 100000000:08d}", role="customer")
        session.add(user)
        await session.flush()
        cust = CustomerProfile(user_id=user.id)
        session.add(cust)
        await session.commit()

        est = await service.calculate_shared_fare_estimate(
            category_id=cat_id,
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_lat=19.0657, dest_lng=72.8687,
            seats_requested=1
        )

        booking = await service.book_shared_ride(
            customer_user_id=user.id,
            category_id=cat_id,
            estimate_id=est["estimate_id"],
            pickup_address="Apollo Bunder",
            pickup_lat=18.9217, pickup_lng=72.8332,
            dest_address="BKC",
            dest_lat=19.0657, dest_lng=72.8687,
            seats_reserved=1,
            fallback_policy="CREATE_NEW_POOL"
        )

        b_id = booking["booking_id"]
        # 1. Transition: BOARDED
        board_res = await service.update_passenger_occupancy(
            booking_id=b_id,
            event_type="BOARDED",
            actor_id="test_driver_id",
            actor_role="driver"
        )
        assert board_res["booking_status"] == "BOARDED"
        assert board_res["current_occupancy"] >= 1

        # 2. Transition: ALIGHTED
        alight_res = await service.update_passenger_occupancy(
            booking_id=b_id,
            event_type="ALIGHTED",
            actor_id="test_driver_id",
            actor_role="driver"
        )
        assert alight_res["booking_status"] == "COMPLETED"
        assert alight_res["current_occupancy"] == 0
