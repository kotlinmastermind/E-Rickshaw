import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.application.services.mapbox_modular_services import (
    LiveRideTrackingService,
    MapRoutingService,
    MapSearchService,
    haversine_km,
    point_in_polygon,
)
from backend.application.services.verified_places_service import (
    delete_verified_place,
    list_verified_places,
    promote_feedback_to_verified_place,
    search_verified_places,
    seed_baseline_places,
    upsert_verified_place,
)
from backend.domain.models import (
    AddressQualityFeedback,
    AdminRole,
    AdminUserRole,
    CustomerProfile,
    DriverLocation,
    DriverProfile,
    EmergencyAlert,
    EmergencyLocationEvent,
    FareRule,
    MapApiUsageLog,
    Ride,
    RoadRestriction,
    Session as UserSession,
    User,
    VehicleCategory,
    VerifiedPlace,
)
from backend.infrastructure.security.crypto import create_jwt_token, hash_secret
from backend.integrations.maps.mapbox_service import MapboxService
from backend.integrations.maps.provider import MapboxProvider, RouteDetails, WorldwideLiveMapsProvider
from backend.main import app
from backend.infrastructure.cache.redis_client import redis_client


def _mock_httpx_response(status_code: int, payload: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    return resp


async def _create_auth_user(db_session, role: str = "customer", is_admin: bool = False):
    uid = f"usr-{uuid.uuid4().hex[:8]}"
    sess_id = f"sess-{uuid.uuid4().hex[:8]}"
    user = User(
        id=uid,
        phone_number=f"+9197{uuid.uuid4().int % 100000000:08d}",
        email=f"{uid}@test.ridego.in",
        full_name=f"Test {role.title()}",
        role="admin" if is_admin else role,
        is_active=True,
        mfa_enabled=is_admin,
    )
    db_session.add(user)
    await db_session.flush()
    db_session.add(
        UserSession(
            id=sess_id,
            user_id=uid,
            token_hash=hash_secret(sess_id),
            is_revoked=False,
            mfa_verified=True,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=2),
        )
    )
    if is_admin:
        role_row = AdminRole(name=f"places_admin_{uid}", is_superuser=True)
        db_session.add(role_row)
        await db_session.flush()
        db_session.add(AdminUserRole(user_id=uid, role_id=role_row.id))
    await db_session.commit()
    token = create_jwt_token(user_id=uid, role=user.role, session_id=sess_id)
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_mapbox_route_calculation():
    service = MapboxService()
    origin = (28.6328, 77.2197)
    destination = (28.6129, 77.2295)

    route = await service.get_directions([origin, destination])
    assert route["success"] is True
    assert route["distance_km"] > 0
    assert route["duration_minutes"] > 0
    assert len(route["points"]) >= 2
    assert "polyline" in route
    assert len(route["steps"]) >= 1


def test_mapbox_directions_serializer_generates_explicit_left_and_right_turn_instructions():
    service = MapboxService(token="pk.test_mapbox_turn_instruction_token")
    serialized = service._serialize_directions_route(
        {
            "geometry": {"coordinates": [[85.1, 25.6], [85.11, 25.61]]},
            "legs": [{"steps": [
                {"name": "Fraser Road", "distance": 300.0, "duration": 30.0,
                 "maneuver": {"type": "turn", "modifier": "right"}},
                {"name": "Station Road", "distance": 200.0, "duration": 20.0,
                 "maneuver": {"type": "turn", "modifier": "left"}},
                {"name": "Fraser Road", "distance": 100.0, "duration": 10.0,
                 "maneuver": {"type": "turn", "modifier": "uturn"}},
            ]}],
        },
        provider="MAPBOX_DIRECTIONS_API",
        route_index=0,
        latency_ms=1.0,
    )
    assert serialized["steps"][0]["instruction"] == "Turn right onto Fraser Road"
    assert serialized["steps"][0]["modifier"] == "right"
    assert serialized["steps"][1]["instruction"] == "Turn left onto Station Road"
    assert serialized["steps"][2]["instruction"] == "Make a U-turn onto Fraser Road"


@pytest.mark.asyncio
async def test_route_preview_rejects_non_road_geometry_instead_of_returning_direct_line(db_session, monkeypatch):
    from fastapi import HTTPException
    from backend.api.routes.location import MapRoutePreviewPayload, route_preview_mapbox

    async def fake_calculate_route(self, **kwargs):
        assert kwargs["alternatives"] is True
        assert kwargs["allow_estimated_fallback"] is False
        return {
            "success": True,
            "provider": "GEODESIC_DIRECT_ESTIMATE",
            "points": [{"latitude": 25.6, "longitude": 85.1}, {"latitude": 25.61, "longitude": 85.11}],
            "distance_km": 1.8,
        }

    monkeypatch.setattr(MapRoutingService, "calculate_route", fake_calculate_route)
    with pytest.raises(HTTPException) as error:
        await route_preview_mapbox(
            MapRoutePreviewPayload(
                origin_lat=25.6,
                origin_lng=85.1,
                destination_lat=25.61,
                destination_lng=85.11,
            ),
            db_session,
        )
    assert error.value.status_code == 503
    assert "No direct shortcut" in error.value.detail


@pytest.mark.asyncio
async def test_mapbox_geocoding_reverse():
    service = MapboxService()
    addr = await service.geocode_reverse(28.6328, 77.2197)
    assert isinstance(addr, str)
    assert len(addr) > 0


@pytest.mark.asyncio
async def test_mapbox_geocoding_forward():
    service = MapSearchService()
    results = await service.search_places("Connaught Place", (28.6328, 77.2197))
    assert isinstance(results, list)
    assert len(results) >= 0


def test_haversine_distance():
    d = haversine_km(28.6328, 77.2197, 28.6129, 77.2295)
    assert 2.0 <= d <= 3.0


def test_geofence_point_in_polygon():
    polygon = [
        (28.6400, 77.2100),
        (28.6400, 77.2300),
        (28.6250, 77.2300),
        (28.6250, 77.2100),
    ]
    assert point_in_polygon(28.6328, 77.2197, polygon) is True
    assert point_in_polygon(28.6129, 77.2295, polygon) is False


@pytest.mark.asyncio
async def test_mapbox_search_box_suggest_and_retrieve_with_cache_and_usage_log(db_session):
    service = MapboxService(token="pk.test_mapbox_searchbox_token")
    suggest_payload = {
        "suggestions": [
            {
                "name": "Rajiv Chowk Metro Station",
                "mapbox_id": "dXJuOm1ieHBvaTpyYWppdl9jaG93aw==",
                "feature_type": "poi",
                "full_address": "Rajiv Chowk Metro Station, Connaught Place, New Delhi, Delhi 110001, India",
                "poi_category": ["metro station", "transit"],
                "distance": 450,
                "context": {
                    "postcode": {"name": "110001"},
                    "place": {"name": "New Delhi"},
                    "district": {"name": "New Delhi"},
                    "region": {"name": "Delhi"},
                },
            }
        ]
    }
    retrieve_payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [77.2197, 28.6328]},
                "properties": {
                    "name": "Rajiv Chowk Metro Station",
                    "mapbox_id": "dXJuOm1ieHBvaTpyYWppdl9jaG93aw==",
                    "feature_type": "poi",
                    "full_address": "Rajiv Chowk Metro Station, Connaught Place, New Delhi, Delhi 110001, India",
                    "poi_category": ["metro station", "transit"],
                    "context": {
                        "postcode": {"name": "110001"},
                        "place": {"name": "New Delhi"},
                        "district": {"name": "New Delhi"},
                        "region": {"name": "Delhi"},
                    },
                },
            }
        ],
    }

    mock_client = MagicMock()
    mock_client.get = AsyncMock(
        side_effect=[
            _mock_httpx_response(200, suggest_payload),
            _mock_httpx_response(200, retrieve_payload),
        ]
    )

    with patch("backend.integrations.maps.mapbox_service.get_http_client", return_value=mock_client):
        suggestions = await service.search_box_suggest(
            query="Rajiv Chowk",
            session_token="sess-tok-123",
            proximity=(0.0, 0.0),
            db=db_session,
        )
        assert len(suggestions) == 1
        item = suggestions[0]
        assert item["mapbox_id"] == "dXJuOm1ieHBvaTpyYWppdl9jaG93aw=="
        assert item["requires_retrieve"] is True
        assert item["latitude"] is None
        assert item["place_type"] == "TRANSIT"
        assert item["pincode"] == "110001"
        assert item["city"] == "New Delhi"
        assert item["state"] == "Delhi"
        assert item["distance_km"] == 0.45

        # Verify suggest HTTP call params including country=IN and proximity=0.0
        suggest_call = mock_client.get.call_args_list[0]
        assert "search/searchbox/v1/suggest" in suggest_call.args[0]
        assert suggest_call.kwargs["params"]["country"] == "IN"
        assert suggest_call.kwargs["params"]["session_token"] == "sess-tok-123"
        assert suggest_call.kwargs["params"]["proximity"] == "0.000000,0.000000"

        # Second suggest call hits Redis cache -> no extra HTTP call
        cached_suggestions = await service.search_box_suggest(
            query="Rajiv Chowk",
            session_token="sess-tok-123",
            proximity=(0.0, 0.0),
            db=db_session,
        )
        assert cached_suggestions == suggestions
        assert mock_client.get.call_count == 1

        # Retrieve resolves coordinates
        retrieved = await service.search_box_retrieve(
            mapbox_id="dXJuOm1ieHBvaTpyYWppdl9jaG93aw==",
            session_token="sess-tok-123",
            db=db_session,
        )
        assert retrieved is not None
        assert retrieved["latitude"] == 28.6328
        assert retrieved["longitude"] == 77.2197
        assert retrieved["requires_retrieve"] is False
        assert retrieved["is_verified"] is True
        assert mock_client.get.call_count == 2

        # Second retrieve hits Redis cache -> no extra HTTP call
        cached_retrieved = await service.search_box_retrieve(
            mapbox_id="dXJuOm1ieHBvaTpyYWppdl9jaG93aw==",
            session_token="sess-tok-123",
            db=db_session,
        )
        assert cached_retrieved == retrieved
        assert mock_client.get.call_count == 2

    # Usage log rows written safely
    logs = (await db_session.execute(select(MapApiUsageLog))).scalars().all()
    assert len(logs) >= 2
    endpoints = {l.endpoint for l in logs}
    assert "/search/searchbox/v1/suggest" in endpoints
    assert "/search/searchbox/v1/retrieve" in endpoints


@pytest.mark.asyncio
async def test_mapbox_geocoding_v5_india_wide_and_provider_delegation():
    service = MapboxService(token="pk.test_mapbox_geocode_token")
    geocode_payload = {
        "features": [
            {
                "id": "locality.12345",
                "text": "Phulwari Sharif",
                "place_name": "Phulwari Sharif, Patna, Bihar 801505, India",
                "place_type": ["locality"],
                "center": [85.0706, 25.5736],
                "properties": {"category": "locality"},
                "context": [
                    {"id": "postcode.1", "text": "801505"},
                    {"id": "place.1", "text": "Patna"},
                    {"id": "district.1", "text": "Patna"},
                    {"id": "region.1", "text": "Bihar"},
                ],
            }
        ]
    }
    mock_client = MagicMock()
    mock_client.get = AsyncMock(return_value=_mock_httpx_response(200, geocode_payload))

    with patch("backend.integrations.maps.mapbox_service.get_http_client", return_value=mock_client):
        res = await service.geocode_forward("Phulwari Sharif", proximity=(0.0, 0.0))
        assert len(res) == 1
        assert res[0]["name"] == "Phulwari Sharif"
        assert res[0]["pincode"] == "801505"
        assert res[0]["city"] == "Patna"
        assert res[0]["state"] == "Bihar"
        assert res[0]["place_type"] == "LOCALITY"

        call_url = mock_client.get.call_args.args[0]
        call_params = mock_client.get.call_args.kwargs["params"]
        assert "Phulwari%20Sharif.json" in call_url
        assert call_params["country"] == "IN"
        assert call_params["language"] == "en"
        assert "postcode" in call_params["types"]
        assert "district" in call_params["types"]
        assert call_params["proximity"] == "0.000000,0.000000"

    # Provider delegation: autocomplete_places & get_place_details with search_box_retrieve
    provider = MapboxProvider("pk.test_mapbox_provider_token")
    retrieve_payload = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [85.0441, 25.5615]},
                "properties": {
                    "name": "AIIMS Patna",
                    "mapbox_id": "sb_aiims_patna",
                    "feature_type": "poi",
                    "full_address": "AIIMS Patna, Phulwari Sharif, Patna, Bihar 801507",
                    "poi_category": ["hospital"],
                    "context": {"postcode": {"name": "801507"}, "place": {"name": "Patna"}},
                },
            }
        ],
    }
    mock_client2 = MagicMock()
    mock_client2.get = AsyncMock(
        side_effect=[
            _mock_httpx_response(200, geocode_payload),
            _mock_httpx_response(200, retrieve_payload),
        ]
    )
    with patch("backend.integrations.maps.mapbox_service.get_http_client", return_value=mock_client2):
        auto = await provider.autocomplete_places("Phulwari Sharif")
        assert len(auto) == 1
        assert auto[0]["provider_mode"] == "MAPBOX_GEOCODING_V5"
        assert mock_client2.get.call_args_list[0].kwargs["params"]["country"] == "IN"

        details = await provider.get_place_details("sb_aiims_patna", session_token="sess-prov-1")
        assert details["available"] is True
        assert details["provider_verified"] is True
        assert details["provider_mode"] == "MAPBOX_SEARCH_BOX_V1"
        assert details["latitude"] == 25.5615
        assert details["longitude"] == 85.0441


@pytest.mark.asyncio
async def test_verified_places_seed_india_search_ranking_and_crud(db_session):
    seed_res1 = await seed_baseline_places(db_session)
    assert seed_res1["seeded"] >= 15
    seed_res2 = await seed_baseline_places(db_session)
    assert seed_res2["seeded"] == 0

    # India PIN code search
    pin_res = await search_verified_places(db_session, "801507")
    assert len(pin_res) >= 1
    assert pin_res[0]["pincode"] == "801507"
    assert pin_res[0]["place_type"] == "HOSPITAL"

    pin_delhi = await search_verified_places(db_session, "110001")
    assert len(pin_delhi) >= 1
    assert pin_delhi[0]["pincode"] == "110001"

    # Village search
    village_res = await search_verified_places(db_session, "Bihta")
    assert any(r["place_type"] == "VILLAGE" and "Bihta" in r["name"] for r in village_res)

    # Hospital search
    hosp_res = await search_verified_places(db_session, "AIIMS Patna")
    assert hosp_res[0]["name"] == "AIIMS Patna"
    assert hosp_res[0]["is_verified"] is True

    # Shop / market search
    shop_res = await search_verified_places(db_session, "Sarojini Nagar Market")
    assert any(r["place_type"] == "SHOP" and "Sarojini" in r["name"] for r in shop_res)

    # Proximity & trip-count ranking: add two shops with same prefix, closer + higher trip count wins
    near = await upsert_verified_place(
        db_session,
        {
            "name": "Patna Central Kirana Store",
            "full_address": "Kankarbagh, Patna, Bihar 800020",
            "place_type": "SHOP",
            "city": "Patna",
            "pincode": "800020",
            "latitude": 25.5996,
            "longitude": 85.1611,
            "verified_trip_count": 250,
            "popularity_score": 8.0,
        },
    )
    far = await upsert_verified_place(
        db_session,
        {
            "name": "Patna Central Hardware Mart",
            "full_address": "Muzaffarpur, Bihar 842001",
            "place_type": "SHOP",
            "city": "Muzaffarpur",
            "pincode": "842001",
            "latitude": 26.1209,
            "longitude": 85.3647,
            "verified_trip_count": 2,
            "popularity_score": 1.0,
        },
    )
    ranked = await search_verified_places(db_session, "Patna Central", proximity=(25.6000, 85.1600))
    assert ranked[0]["id"] == near["id"]
    assert ranked[0]["distance_km"] < ranked[1]["distance_km"]

    # List & promote feedback & delete
    listed = await list_verified_places(db_session, query="Patna Central")
    assert listed["total"] == 2

    fb = AddressQualityFeedback(
        rating=5,
        issue_code="ACCURATE",
        provider_mode="MAPBOX_SEARCH_BOX_V1",
        coordinates_verified=True,
    )
    db_session.add(fb)
    await db_session.commit()
    await db_session.refresh(fb)

    promoted = await promote_feedback_to_verified_place(
        db_session,
        feedback_id=fb.id,
        place_data={
            "name": "Rajgir Glass Bridge",
            "full_address": "Rajgir Nature Safari, Nalanda, Bihar 803116",
            "place_type": "LANDMARK",
            "city": "Rajgir",
            "district": "Nalanda",
            "state": "Bihar",
            "pincode": "803116",
            "latitude": 25.0123,
            "longitude": 85.4150,
        },
    )
    assert promoted["is_verified"] is True
    assert promoted["source"] == "FEEDBACK_PROMOTED"

    del_res = await delete_verified_place(db_session, far["id"])
    assert del_res["deleted"] is True


@pytest.mark.asyncio
async def test_map_search_service_blending_and_deduplication(db_session):
    await seed_baseline_places(db_session)

    mock_mapbox = MagicMock(spec=MapboxService)
    mock_mapbox.has_valid_token.return_value = True
    mock_mapbox.search_box_suggest = AsyncMock(
        return_value=[
            {
                "id": "sb_dup_cp",
                "mapbox_id": "sb_dup_cp",
                "name": "Connaught Place",  # Duplicate with VerifiedPlace DB -> deduped!
                "full_address": "Connaught Place, New Delhi 110001",
                "latitude": None,
                "longitude": None,
                "category": "landmark",
                "place_type": "LANDMARK",
                "pincode": "110001",
                "city": "New Delhi",
                "district": "New Delhi",
                "state": "Delhi",
                "provider": "MAPBOX_SEARCH_BOX_V1",
                "is_verified": False,
                "requires_retrieve": True,
                "distance_km": None,
            },
            {
                "id": "sb_janpath",
                "mapbox_id": "sb_janpath",
                "name": "Janpath Market",
                "full_address": "Janpath Rd, Connaught Place, New Delhi 110001",
                "latitude": None,
                "longitude": None,
                "category": "market",
                "place_type": "SHOP",
                "pincode": "110001",
                "city": "New Delhi",
                "district": "New Delhi",
                "state": "Delhi",
                "provider": "MAPBOX_SEARCH_BOX_V1",
                "is_verified": False,
                "requires_retrieve": True,
                "distance_km": 0.6,
            },
        ]
    )
    mock_mapbox.geocode_forward = AsyncMock(return_value=[])
    mock_mapbox.fallback_open_geocode = AsyncMock(return_value=[])

    svc = MapSearchService(mapbox=mock_mapbox)
    results = await svc.suggest_places(
        query="Connaught Place",
        session_token="sess-blend-1",
        proximity=(28.6328, 77.2197),
        limit=8,
        db=db_session,
    )
    names = [r["name"] for r in results]
    assert "Connaught Place" in names
    assert "Janpath Market" in names
    # Verified DB Connaught Place wins over Search Box duplicate
    cp_items = [r for r in results if r["name"] == "Connaught Place"]
    assert len(cp_items) == 1
    assert cp_items[0]["provider"] == "VERIFIED_PLACES_DB"
    assert cp_items[0]["is_verified"] is True
    assert cp_items[0]["requires_retrieve"] is False

    required_keys = {
        "id", "mapbox_id", "name", "full_address", "latitude", "longitude",
        "category", "place_type", "pincode", "city", "district", "state",
        "provider", "is_verified", "requires_retrieve", "distance_km",
    }
    for item in results:
        assert required_keys.issubset(item.keys())


@pytest.mark.asyncio
async def test_live_ride_telemetry_naive_utc_datetime_and_road_eta(db_session):
    cust_user, _ = await _create_auth_user(db_session, role="customer")
    drv_user, _ = await _create_auth_user(db_session, role="driver")

    cust_prof = CustomerProfile(user_id=cust_user.id)
    drv_prof = DriverProfile(
        user_id=drv_user.id,
        license_number=f"DL-{uuid.uuid4().hex[:6]}",
        approval_status="APPROVED",
    )
    db_session.add_all([cust_prof, drv_prof])
    await db_session.flush()

    fare_rule = (await db_session.execute(select(FareRule).limit(1))).scalar_one()
    ride = Ride(
        customer_id=cust_prof.id,
        assigned_driver_id=drv_prof.id,
        vehicle_category_id=fare_rule.category_id,
        fare_rule_id=fare_rule.id,
        pickup_address="Patna Junction",
        pickup_latitude=25.6032,
        pickup_longitude=85.1376,
        destination_address="AIIMS Patna",
        destination_latitude=25.5615,
        destination_longitude=85.0441,
        start_otp="1234",
        estimated_distance_km=11.5,
        estimated_duration_minutes=28.0,
        estimated_fare_cents=15000,
        status="IN_PROGRESS",
    )
    db_session.add(ride)
    await db_session.flush()

    # Naive UTC timestamp (as returned by SQLite) must NOT raise TypeError
    naive_stale_dt = (datetime.now(timezone.utc) - timedelta(seconds=120)).replace(tzinfo=None)
    loc = DriverLocation(
        driver_id=drv_prof.id,
        latitude=25.5900,
        longitude=85.1100,
        heading=240.0,
        speed=24.0,
        accuracy=6.0,
        recorded_at=naive_stale_dt,
    )
    db_session.add(loc)
    await db_session.commit()

    with patch(
        "backend.application.services.mapbox_modular_services.road_eta_service.compute_pickup_eta",
        new=AsyncMock(
            return_value={
                "distance_km": 8.2,
                "duration_minutes": 19.4,
                "duration_seconds": 1164,
                "provider": "MAPBOX_DIRECTIONS_API",
                "is_road_network_routed": True,
            }
        ),
    ):
        telemetry = await LiveRideTrackingService.get_latest_ride_telemetry(db_session, ride.id)

    assert telemetry is not None
    assert telemetry["is_stale"] is True
    assert telemetry["remaining_distance_km"] == 8.2
    assert telemetry["eta_minutes"] == 19
    assert telemetry["eta_provider"] == "MAPBOX_DIRECTIONS_API"


@pytest.mark.asyncio
async def test_location_search_admin_places_emergency_ping_and_restriction_routes(db_session, monkeypatch):
    from backend.api.deps import _ADMIN_PERMISSION_PATHS
    monkeypatch.setitem(_ADMIN_PERMISSION_PATHS, ("GET", "/location/admin/places"), "admin.geofences.manage")
    monkeypatch.setitem(_ADMIN_PERMISSION_PATHS, ("POST", "/location/admin/places"), "admin.geofences.manage")
    monkeypatch.setitem(_ADMIN_PERMISSION_PATHS, ("POST", "/location/admin/places/seed"), "admin.geofences.manage")
    monkeypatch.setitem(_ADMIN_PERMISSION_PATHS, ("DELETE", "/location/admin/places/{place_id}"), "admin.geofences.manage")

    await seed_baseline_places(db_session)
    cust_user, cust_headers = await _create_auth_user(db_session, role="customer")
    _, admin_headers = await _create_auth_user(db_session, role="admin", is_admin=True)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. POST /api/v1/location/search
        search_resp = await client.post(
            "/api/v1/location/search",
            json={"query": "AIIMS Patna", "proximity_lat": 25.57, "proximity_lng": 85.05},
        )
        assert search_resp.status_code == 200
        search_data = search_resp.json()
        assert search_data["count"] >= 1
        assert search_data["results"][0]["name"] == "AIIMS Patna"

        # 2. POST /api/v1/location/search/suggest & /retrieve
        suggest_resp = await client.post(
            "/api/v1/location/search/suggest",
            json={
                "query": "Rajgir",
                "session_token": "sess-route-1",
                "proximity_lat": 0.0,
                "proximity_lng": 0.0,
            },
        )
        assert suggest_resp.status_code == 200
        s_data = suggest_resp.json()
        assert s_data["count"] >= 1
        place_id = s_data["results"][0]["mapbox_id"]

        retrieve_resp = await client.post(
            "/api/v1/location/search/retrieve",
            json={"mapbox_id": place_id, "session_token": "sess-route-1"},
        )
        assert retrieve_resp.status_code == 200
        r_data = retrieve_resp.json()
        assert r_data["latitude"] is not None
        assert r_data["longitude"] is not None

        # 3. GET /api/v1/location/autocomplete with proximity=0.0 & place_type
        auto_resp = await client.get(
            "/api/v1/location/autocomplete",
            params={"q": "801507", "proximity_lat": 0.0, "proximity_lng": 0.0, "place_type": "HOSPITAL"},
        )
        assert auto_resp.status_code == 200
        assert auto_resp.json()["results"][0]["pincode"] == "801507"

        # 4. Admin Places CRUD (non-admin rejected, admin succeeds)
        unauth_admin = await client.get("/api/v1/location/admin/places", headers=cust_headers)
        assert unauth_admin.status_code in (401, 403)

        create_place = await client.post(
            "/api/v1/location/admin/places",
            json={
                "name": "Nalanda Mahavihara",
                "full_address": "Nalanda University Ruins, Bihar 803111",
                "latitude": 25.1357,
                "longitude": 85.4436,
                "place_type": "LANDMARK",
                "city": "Nalanda",
                "district": "Nalanda",
                "state": "Bihar",
                "pincode": "803111",
            },
            headers=admin_headers,
        )
        assert create_place.status_code == 200
        created_id = create_place.json()["id"]

        list_places = await client.get("/api/v1/location/admin/places?q=Nalanda", headers=admin_headers)
        assert list_places.status_code == 200
        assert any(p["id"] == created_id for p in list_places.json()["places"])

        seed_ep = await client.post("/api/v1/location/admin/places/seed", headers=admin_headers)
        assert seed_ep.status_code == 200
        assert seed_ep.json()["status"] == "SEEDED"

        del_ep = await client.delete(f"/api/v1/location/admin/places/{created_id}", headers=admin_headers)
        assert del_ep.status_code == 200
        assert del_ep.json()["deleted"] is True

        # 5. ARCH-016: Emergency ping without alert_id resolves active alert
        alert = EmergencyAlert(
            triggered_by_user_id=cust_user.id,
            alert_type="SOS_BUTTON",
            latitude=25.6032,
            longitude=85.1376,
            status="ACTIVE",
        )
        db_session.add(alert)
        await db_session.commit()
        await db_session.refresh(alert)

        ping_resp = await client.post(
            "/api/v1/location/emergency-ping",
            json={"latitude": 25.6040, "longitude": 85.1380, "battery_level": 72.0},
            headers=cust_headers,
        )
        assert ping_resp.status_code == 200
        ping_data = ping_resp.json()
        assert ping_data["status"] == "EMERGENCY_PING_RECORDED"
        assert ping_data["alert_id"] == alert.id

        # 6. ARCH-017: Authenticated user can report a road restriction cleared
        restr = RoadRestriction(
            title="Monsoon Waterlogging - Bailey Road",
            description="Temporary waterlogging near flyover",
            restriction_type="MONSOON_WATERLOGGING",
            latitude=25.6095,
            longitude=85.0980,
            radius_meters=300.0,
            is_active=True,
        )
        db_session.add(restr)
        await db_session.commit()
        await db_session.refresh(restr)

        clear_resp = await client.post(
            f"/api/v1/location/road-restrictions/{restr.id}/report-cleared",
            json={"notes": "Water drained, traffic flowing"},
            headers=cust_headers,
        )
        assert clear_resp.status_code == 200
        clear_data = clear_resp.json()
        assert clear_data["status"] == "REPORTED_CLEARED"
        assert clear_data["is_active"] is False


@pytest.mark.asyncio
async def test_map_search_cache_isolated_between_search_box_sessions(monkeypatch):
    cache = {}

    async def fake_get_json(key):
        return cache.get(key)

    async def fake_set_json(key, value, ex=None):
        cache[key] = value
        return True

    async def fake_get(_key):
        return None

    monkeypatch.setattr(redis_client, "get", fake_get)
    monkeypatch.setattr(redis_client, "get_json", fake_get_json)
    monkeypatch.setattr(redis_client, "set_json", fake_set_json)

    mock_mapbox = MagicMock(spec=MapboxService)
    mock_mapbox.has_valid_token.return_value = True
    mock_mapbox.search_box_suggest = AsyncMock(
        side_effect=[
            [{
                "id": "suggestion-session-a",
                "mapbox_id": "suggestion-session-a",
                "name": "Patna Junction",
                "full_address": "Patna Junction, Patna, Bihar, India",
                "latitude": None,
                "longitude": None,
                "place_type": "TRANSIT",
                "provider": "MAPBOX_SEARCH_BOX_V1",
                "is_verified": False,
                "requires_retrieve": True,
            }],
            [{
                "id": "suggestion-session-b",
                "mapbox_id": "suggestion-session-b",
                "name": "Patna Junction",
                "full_address": "Patna Junction, Patna, Bihar, India",
                "latitude": None,
                "longitude": None,
                "place_type": "TRANSIT",
                "provider": "MAPBOX_SEARCH_BOX_V1",
                "is_verified": False,
                "requires_retrieve": True,
            }],
        ]
    )
    mock_mapbox.geocode_forward = AsyncMock(return_value=[])
    mock_mapbox.fallback_open_geocode = AsyncMock(return_value=[])

    service = MapSearchService(mapbox=mock_mapbox)
    first = await service.suggest_places(
        query="Patna Junction",
        session_token="session-token-a",
        limit=8,
        db=None,
    )
    second = await service.suggest_places(
        query="Patna Junction",
        session_token="session-token-b",
        limit=8,
        db=None,
    )

    assert first[0]["mapbox_id"] == "suggestion-session-a"
    assert second[0]["mapbox_id"] == "suggestion-session-b"
    assert mock_mapbox.search_box_suggest.await_count == 2
    assert mock_mapbox.search_box_suggest.await_args_list[0].kwargs["session_token"] == "session-token-a"
    assert mock_mapbox.search_box_suggest.await_args_list[1].kwargs["session_token"] == "session-token-b"
    assert len(cache) == 2


@pytest.mark.asyncio
async def test_location_config_never_exposes_sk_secret_and_reports_valid_pk(monkeypatch):
    from backend.core.config import settings

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        monkeypatch.setattr(settings, "MAPBOX_PUBLIC_TOKEN", "  pk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InRlc3RwdWJsaWMifQ==  ")
        ok_res = await client.get("/api/v1/location/config")
        assert ok_res.status_code == 200
        body_ok = ok_res.json()
        assert body_ok["mapbox_public_token"].startswith("pk.")
        assert body_ok["token_valid_prefix"] is True
        assert body_ok["has_secret_token_misconfiguration"] is False

        monkeypatch.setattr(settings, "MAPBOX_PUBLIC_TOKEN", "sk.eyJ1IjoidmFpc2VudHJhIiwiYSI6InNlY3JldGxlYWtwcmV2ZW50In0=")
        sk_res = await client.get("/api/v1/location/config")
        assert sk_res.status_code == 200
        body_sk = sk_res.json()
        assert body_sk["mapbox_public_token"] == ""
        assert body_sk["token_valid_prefix"] is False
        assert body_sk["has_secret_token_misconfiguration"] is True

        monkeypatch.setattr(settings, "MAPBOX_PUBLIC_TOKEN", "pk.your_mapbox_placeholder_token_value")
        ph_res = await client.get("/api/v1/location/config")
        assert ph_res.status_code == 200
        body_ph = ph_res.json()
        assert body_ph["mapbox_public_token"] == ""
        assert body_ph["token_configured"] is False
        assert body_ph["token_valid_prefix"] is False
        assert body_ph["has_secret_token_misconfiguration"] is False


@pytest.mark.asyncio
async def test_navigation_guidance_returns_full_road_geometry(monkeypatch):
    provider = WorldwideLiveMapsProvider()
    road_points = [
        {"latitude": 25.60, "longitude": 85.10},
        {"latitude": 25.605, "longitude": 85.105},
        {"latitude": 25.61, "longitude": 85.11},
    ]
    route = RouteDetails(
        distance_km=1.8,
        duration_minutes=7.0,
        polyline="road-polyline",
        provider="OSRM_WORLDWIDE_DRIVING",
        points=road_points,
        steps=[{"instruction": "Turn right", "maneuver": "RIGHT", "distance_meters": 300.0}],
    )
    monkeypatch.setattr(provider, "get_route", AsyncMock(return_value=route))

    guidance = await provider.get_navigation_guidance(25.60, 85.10, 25.61, 85.11)

    assert guidance["success"] is True
    assert guidance["provider_mode"] == "OSRM_WORLDWIDE_DRIVING"
    assert guidance["points"] == road_points
    assert guidance["steps"][0]["instruction"] == "Turn right"


@pytest.mark.asyncio
async def test_navigation_guidance_rejects_geodesic_direct_estimate(monkeypatch):
    provider = WorldwideLiveMapsProvider()
    direct_estimate = RouteDetails(
        distance_km=1.8,
        duration_minutes=7.0,
        polyline="direct-line",
        provider="GEODESIC_DIRECT_ESTIMATE",
        points=[
            {"latitude": 25.60, "longitude": 85.10},
            {"latitude": 25.61, "longitude": 85.11},
        ],
        steps=[{"instruction": "Estimated direct distance only", "maneuver": "STRAIGHT"}],
    )
    monkeypatch.setattr(provider, "get_route", AsyncMock(return_value=direct_estimate))

    guidance = await provider.get_navigation_guidance(25.60, 85.10, 25.61, 85.11)

    assert guidance["success"] is False
    assert guidance["provider_mode"] == "NO_ROAD_ROUTE"
    assert guidance["points"] == []
    assert guidance["steps"] == []

@pytest.mark.asyncio
async def test_mapbox_provider_preserves_successful_osrm_fallback_without_second_request(monkeypatch):
    provider = MapboxProvider("pk.test_navigation_token")
    road_points = [
        {"latitude": 25.6000, "longitude": 85.1000},
        {"latitude": 25.6040, "longitude": 85.1050},
        {"latitude": 25.6100, "longitude": 85.1100},
    ]
    provider._service.has_valid_token = MagicMock(return_value=True)
    provider._service.get_directions = AsyncMock(return_value={
        "success": True,
        "provider": "OSRM_ROAD_FALLBACK",
        "distance_km": 1.8,
        "duration_minutes": 7.0,
        "polyline": "road-network-polyline",
        "points": road_points,
        "steps": [
            {
                "instruction": "Turn left onto Station Road",
                "maneuver": "turn",
                "modifier": "left",
                "distance_meters": 350.0,
                "duration_seconds": 45.0,
            }
        ],
    })
    retry_route = AsyncMock()
    monkeypatch.setattr(provider.fallback, "get_route", retry_route)

    route = await provider.get_route(25.6000, 85.1000, 25.6100, 85.1100)

    assert route.provider == "OSRM_WORLDWIDE_DRIVING"
    assert route.traffic_aware is False
    assert [
        (point["latitude"], point["longitude"]) for point in route.points
    ] == [
        (point["latitude"], point["longitude"]) for point in road_points
    ]
    assert route.steps[0]["maneuver"] == "LEFT"
    provider._service.get_directions.assert_awaited_once()
    retry_route.assert_not_awaited()

    guidance = await provider.get_navigation_guidance(25.6000, 85.1000, 25.6100, 85.1100)

    assert guidance["success"] is True
    assert guidance["provider_mode"] == "OSRM_WORLDWIDE_DRIVING"
    assert [
        (point["latitude"], point["longitude"]) for point in guidance["points"]
    ] == [
        (point["latitude"], point["longitude"]) for point in road_points
    ]
    assert guidance["steps"][0]["maneuver"] == "LEFT"
    retry_route.assert_not_awaited()

