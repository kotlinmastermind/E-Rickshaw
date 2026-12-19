"""Regression tests for selected road-route persistence and pan-India driver admin alerts."""
import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.application.services.auth_service import AuthService
from backend.application.services.fare_service import FareService
from backend.application.services.ride_service import RideService
from backend.application.services.tracking_advanced_service import TrackingAdvancedService
from backend.domain.models import (
    CustomerProfile,
    FareRule,
    Notification,
    Ride,
    RideRoute,
    User,
    VehicleCategory,
)


async def _create_test_ride(db_session, *, suffix: str, route_preference: str = "FASTEST", status: str = "REQUESTED"):
    rider = User(
        id=f"user_rider_{suffix}",
        phone_number=f"+9198{uuid.uuid4().int % 100000000:08d}",
        role="customer",
        full_name="Patna Rider",
        is_active=True,
    )
    customer = CustomerProfile(id=f"cust_{suffix}", user_id=rider.id)
    cat = VehicleCategory(
        id=f"cat_{suffix}",
        code=f"EV_{suffix.upper()}",
        name="EV Test",
        capacity=4,
        sort_order=10,
        is_active=True,
    )
    rule = FareRule(
        id=f"fr_{suffix}",
        category_id=cat.id,
        version=1,
        base_fare_cents=2500,
        per_km_cents=1000,
        per_minute_cents=100,
        minimum_fare_cents=3500,
        cancellation_fee_cents=1000,
        is_active=True,
    )
    ride = Ride(
        id=f"ride_{suffix}",
        customer_id=customer.id,
        vehicle_category_id=cat.id,
        fare_rule_id=rule.id,
        pickup_latitude=25.6093,
        pickup_longitude=85.1376,
        pickup_address="Patna Junction",
        destination_latitude=25.6850,
        destination_longitude=85.2050,
        destination_address="Hajipur Station",
        start_otp="4829",
        estimated_distance_km=16.5,
        estimated_duration_minutes=35.0,
        estimated_fare_cents=18500,
        final_fare_cents=18500,
        status=status,
        route_preference=route_preference,
    )
    db_session.add_all([rider, customer, cat, rule, ride])
    await db_session.flush()
    return rider, ride


@pytest.mark.asyncio
async def test_tracking_route_preview_returns_persisted_selected_route_without_dummy_coords(db_session):
    suffix = uuid.uuid4().hex[:6]
    rider, ride = await _create_test_ride(
        db_session,
        suffix=suffix,
        route_preference="Alternative 1 (NH31)",
        status="IN_PROGRESS",
    )
    waypoints = [
        {"latitude": 25.6093, "longitude": 85.1376},
        {"latitude": 25.6420, "longitude": 85.1710},
        {"latitude": 25.6850, "longitude": 85.2050},
    ]
    saved_route = RideRoute(
        id=f"rr_{suffix}",
        ride_id=ride.id,
        polyline="encoded_alt_1",
        distance_km=19.4,
        duration_minutes=41.0,
        route_label="[VALHALLA_OSM_CAR] Alternative 1 (NH31)",
        traffic_aware=False,
        waypoints_json=json.dumps(waypoints),
        steps_json=json.dumps([
            {"instruction": "Turn right onto NH31", "maneuver": "turn", "modifier": "right", "distance_meters": 240.0},
            {"instruction": "Turn left onto Station Road", "maneuver": "turn", "modifier": "left", "distance_meters": 180.0},
        ]),
    )
    db_session.add(saved_route)
    await db_session.flush()

    preview = await TrackingAdvancedService(db_session).get_route_preview(ride.id, rider)

    assert preview["ride_id"] == ride.id
    assert preview["route_label"] == "Alternative 1 (NH31)"
    assert preview["distance_km"] == pytest.approx(19.4)
    assert preview["estimated_minutes"] == pytest.approx(41.0)
    assert preview["polyline"] == "encoded_alt_1"
    assert preview["traffic_aware"] is False
    assert len(preview["points"]) == 3
    assert preview["points"][1]["latitude"] == pytest.approx(25.6420)
    assert preview["points"][1]["longitude"] == pytest.approx(85.1710)
    assert preview["steps"][0]["instruction"] == "Turn right onto NH31"
    assert preview["steps"][0]["modifier"] == "right"
    # Must never contain hardcoded Mumbai dummy points
    assert all(pt["latitude"] > 25.0 for pt in preview["points"])


@pytest.mark.asyncio
async def test_tracking_route_preview_fails_closed_when_saved_and_live_routes_unavailable(db_session):
    suffix = uuid.uuid4().hex[:6]
    rider, ride = await _create_test_ride(db_session, suffix=f"nr_{suffix}")

    with patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
        new=AsyncMock(return_value={"success": False, "provider": "NONE", "points": []}),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await TrackingAdvancedService(db_session).get_route_preview(ride.id, rider)

    assert exc_info.value.status_code == 503


@pytest.mark.asyncio
async def test_ride_service_persist_ride_route_selects_requested_alternative(db_session):
    suffix = uuid.uuid4().hex[:6]
    _, ride = await _create_test_ride(db_session, suffix=f"alt_{suffix}")
    await db_session.commit()

    routes_payload = {
        "success": True,
        "provider": "VALHALLA_OSM_CAR",
        "distance_km": 14.0,
        "duration_minutes": 30.0,
        "polyline": "fast_poly",
        "points": [
            {"latitude": 25.6093, "longitude": 85.1376},
            {"latitude": 25.6850, "longitude": 85.2050},
        ],
        "routes": [
            {
                "route_index": 0,
                "route_label": "Fastest road route",
                "distance_km": 14.0,
                "duration_minutes": 30.0,
                "polyline": "fast_poly",
                "points": [
                    {"latitude": 25.6093, "longitude": 85.1376},
                    {"latitude": 25.6850, "longitude": 85.2050},
                ],
                "steps": [{"instruction": "Continue on Main Road", "maneuver": "continue", "modifier": "straight", "distance_meters": 14000.0}],
                "provider": "VALHALLA_OSM_CAR",
            },
            {
                "route_index": 1,
                "route_label": "Alternative via JP Setu",
                "distance_km": 18.2,
                "duration_minutes": 38.0,
                "polyline": "alt_poly_1",
                "points": [
                    {"latitude": 25.6093, "longitude": 85.1376},
                    {"latitude": 25.6455, "longitude": 85.1120},
                    {"latitude": 25.6850, "longitude": 85.2050},
                ],
                "steps": [
                    {"instruction": "Turn right onto JP Setu", "maneuver": "turn", "modifier": "right", "distance_meters": 8500.0},
                    {"instruction": "Turn left onto NH31", "maneuver": "turn", "modifier": "left", "distance_meters": 9700.0},
                ],
                "provider": "VALHALLA_OSM_CAR",
            },
        ],
    }

    with patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
        new=AsyncMock(return_value=routes_payload),
    ) as calc_mock:
        saved = await RideService(db_session).persist_ride_route(ride, selected_route_index=1)

    calc_mock.assert_awaited_once()
    assert calc_mock.await_args.kwargs["alternatives"] is True
    assert saved is not None
    assert saved.route_label == "[VALHALLA_OSM_CAR] Alternative via JP Setu"
    assert saved.distance_km == pytest.approx(18.2)
    assert saved.duration_minutes == pytest.approx(38.0)
    assert saved.polyline == "alt_poly_1"
    assert json.loads(saved.steps_json) == routes_payload["routes"][1]["steps"]
    assert ride.estimated_distance_km == pytest.approx(18.2)
    assert ride.estimated_duration_minutes == pytest.approx(38.0)
    assert ride.route_preference == "Alternative via JP Setu"


@pytest.mark.asyncio
async def test_ride_service_fails_booking_when_primary_vehicle_route_cannot_be_persisted(db_session):
    suffix = uuid.uuid4().hex[:6]
    _, ride = await _create_test_ride(db_session, suffix=f"primary_route_down_{suffix}")
    await db_session.commit()

    with patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
        new=AsyncMock(return_value={
            "success": False,
            "provider": "NO_ROAD_ROUTE",
            "vehicle_class": "car",
            "points": [],
            "routes": [],
            "error": "Valhalla unavailable",
        }),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await RideService(db_session).persist_ride_route(ride, selected_route_index=0)

    assert exc_info.value.status_code == 503
    assert "booking was not created" in exc_info.value.detail.lower()


@pytest.mark.asyncio
async def test_fare_service_uses_selected_route_alternative_from_shared_directions_source(db_session):
    fare_service = FareService(db_session)
    route_data = {
        "success": True,
        "provider": "VALHALLA_OSM_CAR",
        "routes": [
            {
                "route_index": 0,
                "distance_km": 10.0,
                "duration_minutes": 20.0,
                "route_label": "Fastest route",
                "polyline": "fast-polyline",
                "points": [
                    {"latitude": 25.6093, "longitude": 85.1376},
                    {"latitude": 25.6850, "longitude": 85.2050},
                ],
                "provider": "VALHALLA_OSM_CAR",
                "steps": [],
            },
            {
                "route_index": 1,
                "distance_km": 14.5,
                "duration_minutes": 29.0,
                "route_label": "Alternative via JP Setu",
                "polyline": "alternative-polyline",
                "points": [
                    {"latitude": 25.6093, "longitude": 85.1376},
                    {"latitude": 25.6400, "longitude": 85.1500},
                    {"latitude": 25.6850, "longitude": 85.2050},
                ],
                "provider": "VALHALLA_OSM_CAR",
                "steps": [],
            },
        ],
    }

    preliminary = MagicMock(origin_city_code="PAT")
    area_service_mock = MagicMock()
    area_service_mock._polygon.return_value = None
    area_service_mock.evaluate_route_serviceability = AsyncMock(
        side_effect=[preliminary, MagicMock(trip_scope="SAME_AREA")]
    )
    area_index_mock = MagicMock()
    area_index_mock.split_route.return_value = [{"service_area_id": "sa-1", "distance_km": 14.5}]

    with patch(
        "backend.application.services.route_area_index.get_route_area_index_for_bbox",
        new=AsyncMock(return_value=area_index_mock),
    ), patch(
        "backend.application.services.service_area_service.ServiceAreaService",
        return_value=area_service_mock,
    ), patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
        new=AsyncMock(return_value=route_data),
    ) as calculate_route:
        ctx = await fare_service._prepare_route_pricing_context(
            pickup_lat=25.6093,
            pickup_lng=85.1376,
            dest_lat=25.6850,
            dest_lng=85.2050,
            route_index=1,
        )

    calculate_route.assert_awaited_once()
    assert calculate_route.await_args.kwargs["alternatives"] is True
    assert calculate_route.await_args.kwargs["allow_estimated_fallback"] is False
    assert ctx.route.distance_km == pytest.approx(14.5)
    assert ctx.route.route_label == "Alternative via JP Setu"
    assert ctx.route.polyline == "alternative-polyline"


@pytest.mark.asyncio
async def test_fare_service_rejects_selected_alternative_when_provider_returns_only_primary(db_session):
    fare_service = FareService(db_session)
    with patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
        new=AsyncMock(return_value={
            "success": True,
            "provider": "VALHALLA_OSM_CAR",
            "routes": [{
                "route_index": 0,
                "distance_km": 10.0,
                "duration_minutes": 20.0,
                "points": [
                    {"latitude": 25.6093, "longitude": 85.1376},
                    {"latitude": 25.6850, "longitude": 85.2050},
                ],
            }],
        }),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await fare_service._prepare_route_pricing_context(
                pickup_lat=25.6093,
                pickup_lng=85.1376,
                dest_lat=25.6850,
                dest_lng=85.2050,
                route_index=1,
            )
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_ride_service_rejects_unavailable_selected_alternative_before_booking_commit(db_session):
    suffix = uuid.uuid4().hex[:6]
    _, ride = await _create_test_ride(db_session, suffix=f"missing_alt_{suffix}")
    await db_session.commit()

    with patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
        new=AsyncMock(return_value={
            "success": True,
            "provider": "MAPBOX_DIRECTIONS_API",
            "routes": [{
                "route_index": 0,
                "route_label": "Fastest",
                "distance_km": 10.0,
                "duration_minutes": 20.0,
                "polyline": "primary",
                "points": [
                    {"latitude": 25.6093, "longitude": 85.1376},
                    {"latitude": 25.6850, "longitude": 85.2050},
                ],
            }],
        }),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await RideService(db_session).persist_ride_route(ride, selected_route_index=1)
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_pan_india_driver_registration_creates_admin_notification_with_locality(db_session):
    suffix = uuid.uuid4().hex[:6]
    admin = User(
        id=f"admin_notify_{suffix}",
        phone_number=f"+9196{uuid.uuid4().int % 100000000:08d}",
        role="admin",
        full_name="Ops Admin",
        is_active=True,
    )
    category = VehicleCategory(
        id=f"cat_driver_{suffix}",
        code=f"EV_DRV_{suffix.upper()}",
        name="Driver Test EV",
        capacity=4,
        sort_order=20,
        is_active=True,
    )
    db_session.add_all([admin, category])
    await db_session.flush()

    reg_res = await AuthService(db_session).register_driver_account(
        phone_number=f"+9195{uuid.uuid4().int % 100000000:08d}",
        full_name="Ramesh Bora",
        password="DriverStrongPassword#2026",
        license_number=f"AS01{suffix.upper()}99",
        vehicle_type=category.code,
        state_code="AS",
        state_name="Assam",
        city_name="Guwahati",
        locality_name="Dispur",
        postal_code="781006",
        home_latitude=26.1445,
        home_longitude=91.7362,
    )

    assert reg_res["approval_status"] == "PENDING"
    assert reg_res["service_locality"]["state_code"] == "AS"
    assert reg_res["service_locality"]["city_name"] == "Guwahati"

    notif = (
        await db_session.execute(
            select(Notification).where(
                Notification.user_id == admin.id,
                Notification.event_type == "DRIVER_REGISTRATION_SUBMITTED",
            )
        )
    ).scalars().first()
    assert notif is not None
    assert "Assam" in notif.title
    assert "Guwahati" in notif.body
    data = json.loads(notif.data_json)
    assert data["state_code"] == "AS"
    assert data["city_name"] == "Guwahati"
    assert data["locality_name"] == "Dispur"
    assert data["approval_status"] == "PENDING"


@pytest.mark.asyncio
async def test_route_index_out_of_range_is_rejected_with_422(db_session):
    fare_service = FareService(db_session)
    with pytest.raises(HTTPException) as exc_info:
        await fare_service._prepare_route_pricing_context(
            pickup_lat=25.6093,
            pickup_lng=85.1376,
            dest_lat=25.6850,
            dest_lng=85.2050,
            route_index=3,
        )
    assert exc_info.value.status_code == 422

    with pytest.raises(HTTPException) as neg_exc:
        await fare_service._prepare_route_pricing_context(
            pickup_lat=25.6093,
            pickup_lng=85.1376,
            dest_lat=25.6850,
            dest_lng=85.2050,
            route_index=-1,
        )
    assert neg_exc.value.status_code == 422

    with pytest.raises(HTTPException) as ride_exc:
        await RideService(db_session).create_ride_request(
            customer_user_id="missing",
            category_id="cat",
            pickup_address="Patna",
            destination_address="Hajipur",
            pickup_latitude=25.6093,
            pickup_longitude=85.1376,
            destination_latitude=25.6850,
            destination_longitude=85.2050,
            selected_route_index=5,
        )
    assert ride_exc.value.status_code == 422


@pytest.mark.asyncio
async def test_tracking_route_preview_recalculates_unmarked_legacy_route_for_booked_vehicle(db_session):
    suffix = uuid.uuid4().hex[:6]
    rider, ride = await _create_test_ride(
        db_session,
        suffix=f"legacy_{suffix}",
        status="IN_PROGRESS",
    )
    legacy_route = RideRoute(
        id=f"rr_legacy_{suffix}",
        ride_id=ride.id,
        polyline="legacy_car_polyline",
        distance_km=17.0,
        duration_minutes=38.0,
        route_label="Old Mapbox road route",
        waypoints_json=json.dumps([
            {"latitude": 25.6093, "longitude": 85.1376},
            {"latitude": 25.6850, "longitude": 85.2050},
        ]),
        steps_json=json.dumps([]),
    )
    db_session.add(legacy_route)
    await db_session.flush()

    recalculated = {
        "success": True,
        "provider": "VALHALLA_OSM_CAR",
        "vehicle_class": "car",
        "distance_km": 16.1,
        "duration_minutes": 34.0,
        "polyline": "new_vehicle_profile_polyline",
        "route_label": "Fastest vehicle-access route",
        "points": [
            {"latitude": 25.6093, "longitude": 85.1376},
            {"latitude": 25.6450, "longitude": 85.1700},
            {"latitude": 25.6850, "longitude": 85.2050},
        ],
        "steps": [{"instruction": "Continue on verified road", "maneuver": "continue"}],
        "routes": [],
        "alternatives": [],
        "attribution": "© OpenStreetMap contributors",
    }

    with patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.calculate_route",
        new=AsyncMock(return_value=recalculated),
    ) as route_mock, patch(
        "backend.application.services.mapbox_modular_services.MapRoutingService.save_ride_route",
        new=AsyncMock(),
    ) as save_mock:
        preview = await TrackingAdvancedService(db_session).get_route_preview(ride.id, rider)

    assert route_mock.await_args.kwargs["vehicle_class"] == "car"
    save_mock.assert_awaited_once()
    assert preview["polyline"] == "new_vehicle_profile_polyline"
    assert preview["distance_km"] == pytest.approx(16.1)
    assert preview["route_label"] == "Fastest vehicle-access route"
    assert len(preview["points"]) == 3
