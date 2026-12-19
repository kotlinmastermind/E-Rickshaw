from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.application.services.mapbox_modular_services import MapRoutingService, MapSearchService
from backend.application.services.vehicle_routing import (
    resolve_vehicle_class,
    valhalla_costing_for_vehicle,
    vehicle_max_speed_kph,
)
from backend.application.services.verified_places_service import normalize_place_text
from backend.core.config import settings
from backend.integrations.maps.osm_routing_service import ValhallaRoutingService


def test_indian_place_normalization_preserves_devanagari_and_combining_marks():
    assert normalize_place_text("चौक") == "चौक"
    assert normalize_place_text(" गांधी-मैदान ") == "गांधी मैदान"
    assert normalize_place_text("AIIMS Patna") == "aiims patna"


def test_local_spelling_variants_match_hindi_and_hinglish_chowk_bazaar_and_lane():
    from backend.application.services.verified_places_service import expand_place_query_variants

    assert "chowk" in expand_place_query_variants("Chauk")
    assert "चौक" in expand_place_query_variants("Chok")
    assert "bazaar" in expand_place_query_variants("बाज़ार")
    assert "gully" in expand_place_query_variants("गली")
    assert "मोहल्ला" in expand_place_query_variants("Mohalla")


def test_vehicle_classes_use_distinct_access_profiles():
    assert resolve_vehicle_class("E_RICKSHAW_STANDARD") == "e_rickshaw"
    assert resolve_vehicle_class("AUTO_RICKSHAW") == "e_rickshaw"
    assert resolve_vehicle_class("TWO_WHEELER_BIKE") == "two_wheeler"
    assert resolve_vehicle_class("MOTORCYCLE") == "two_wheeler"
    assert resolve_vehicle_class("CAR_SEDAN") == "car"
    assert resolve_vehicle_class("AUTOMOBILE_SEDAN") == "car"
    assert resolve_vehicle_class("AUTO_RICKSHAW") == "e_rickshaw"
    assert resolve_vehicle_class("THREE_WHEELER_STANDARD") == "e_rickshaw"

    assert valhalla_costing_for_vehicle("car") == "auto"
    assert valhalla_costing_for_vehicle("two_wheeler") == "motorcycle"
    assert valhalla_costing_for_vehicle("e_rickshaw") == "motor_scooter"
    assert vehicle_max_speed_kph("e_rickshaw") < vehicle_max_speed_kph("two_wheeler")


def test_destination_ranking_prefers_exact_hindi_name_and_keeps_close_same_name_shops():
    results = MapSearchService._rank_places(
        [
            {
                "id": "shop-1",
                "name": "गांधी मैदान चौक",
                "full_address": "गांधी मैदान चौक, पटना, बिहार",
                "latitude": 25.61810,
                "longitude": 85.14400,
                "city": "पटना",
                "is_verified": False,
                "aliases": ["गांधी मैदान"],
            },
            {
                "id": "shop-2",
                "name": "गांधी मैदान चौक",
                "full_address": "गांधी मैदान चौक के पास, पटना, बिहार",
                "latitude": 25.61855,
                "longitude": 85.14430,
                "city": "पटना",
                "is_verified": False,
                "aliases": [],
            },
            {
                "id": "less-exact",
                "name": "गांधी मैदान",
                "full_address": "गांधी मैदान, पटना, बिहार",
                "latitude": 25.61800,
                "longitude": 85.14400,
                "city": "पटना",
                "is_verified": True,
                "aliases": [],
            },
        ],
        query="गांधी मैदान चौक",
        limit=10,
        proximity=(25.6180, 85.1440),
    )
    assert [item["id"] for item in results[:2]] == ["shop-1", "shop-2"]
    assert len({item["id"] for item in results}) == 3


@pytest.mark.asyncio
async def test_car_routing_does_not_fall_back_to_generic_mapbox_when_osm_is_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "")
    mapbox = MagicMock()
    mapbox.get_directions = AsyncMock()

    result = await MapRoutingService(mapbox=mapbox).calculate_route(
        origin=(25.6180, 85.1440),
        destination=(25.6200, 85.1500),
        alternatives=True,
        allow_estimated_fallback=False,
        vehicle_class="car",
    )

    assert result["success"] is False
    assert result["provider"] == "NO_ROAD_ROUTE"
    assert result["vehicle_class"] == "car"
    mapbox.get_directions.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_car_routing_does_not_fall_back_to_car_profile(monkeypatch):
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "")
    mapbox = MagicMock()
    mapbox.get_directions = AsyncMock()

    result = await MapRoutingService(mapbox=mapbox).calculate_route(
        origin=(25.6180, 85.1440),
        destination=(25.6200, 85.1500),
        alternatives=True,
        allow_estimated_fallback=False,
        vehicle_class="two_wheeler",
    )

    assert result["success"] is False
    assert result["provider"] == "NO_ROAD_ROUTE"
    assert result["vehicle_class"] == "two_wheeler"
    mapbox.get_directions.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vehicle_class", "expected_costing", "expected_speed"),
    [
        ("two_wheeler", "motorcycle", None),
        ("e_rickshaw", "motor_scooter", 35),
        ("car", "auto", None),
    ],
)
async def test_valhalla_request_uses_the_vehicle_specific_costing(
    monkeypatch, vehicle_class, expected_costing, expected_speed
):
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "https://routing.example.test")
    monkeypatch.setattr(settings, "VALHALLA_API_KEY", "test-key")

    payload = {
        "routes": [
            {
                "distance": 1250.0,
                "duration": 360.0,
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[85.1440, 25.6180], [85.1500, 25.6200]],
                },
                "legs": [
                    {
                        "steps": [
                            {
                                "name": "Local Road",
                                "distance": 1250.0,
                                "duration": 360.0,
                                "maneuver": {"type": "depart", "modifier": "straight"},
                            }
                        ]
                    }
                ],
            }
        ]
    }
    response = SimpleNamespace(status_code=200, json=lambda: payload)
    client = SimpleNamespace(post=AsyncMock(return_value=response))
    resolver = AsyncMock(return_value=client)
    monkeypatch.setattr("backend.integrations.maps.osm_routing_service._resolve_http_client", resolver)

    result = await ValhallaRoutingService().get_directions(
        [(25.6180, 85.1440), (25.6200, 85.1500)],
        vehicle_class=vehicle_class,
        alternatives=True,
    )

    assert result["success"] is True
    assert result["provider"] == f"VALHALLA_OSM_{vehicle_class.upper()}"
    assert result["source"] == "OPENSTREETMAP"
    request = client.post.await_args.kwargs["json"]
    assert request["costing"] == expected_costing
    assert request["alternates"] == 2
    if expected_speed is not None:
        assert request["costing_options"][expected_costing]["top_speed"] == expected_speed
    elif vehicle_class == "car":
        assert request["costing_options"]["auto"] == {
            "width": 1.9,
            "height": 2.0,
            "length": 4.5,
            "weight": 2.0,
        }
    else:
        assert expected_costing not in request["costing_options"]
    assert client.post.await_args.args[0] == "https://routing.example.test/route"



@pytest.mark.asyncio
async def test_blended_search_queries_local_photon_with_chowk_spelling_variants(monkeypatch):
    monkeypatch.setattr(settings, "OSM_PHOTON_API_URL", "http://photon.test:2322")
    mock_mapbox = MagicMock()
    mock_mapbox.geocode_forward = AsyncMock(return_value=[])

    async def photon_search(query, proximity=None, limit=20):
        if query == "chowk":
            return [{
                "id": "osm_chowk_1",
                "mapbox_id": "osm_chowk_1",
                "name": "Gandhi Maidan Chowk",
                "full_address": "Gandhi Maidan Chowk, Patna, Bihar",
                "latitude": 25.6181,
                "longitude": 85.1440,
                "place_type": "ROAD",
                "provider": "OPENSTREETMAP_PHOTON",
                "is_verified": False,
                "requires_retrieve": False,
            }]
        return []

    mock_mapbox.fallback_open_geocode = AsyncMock(side_effect=photon_search)
    results = await MapSearchService(mapbox=mock_mapbox).suggest_places(
        query="Chauk",
        session_token="session-variant",
        proximity=(25.6180, 85.1440),
        limit=20,
        db=None,
    )

    assert [item["id"] for item in results] == ["osm_chowk_1"]
    queried = {call.args[0] for call in mock_mapbox.fallback_open_geocode.await_args_list}
    assert {"chauk", "chowk", "chok", "चौक"}.issubset(queried)


@pytest.mark.asyncio
async def test_photon_adapter_maps_local_street_poi_to_verified_coordinates(monkeypatch):
    from backend.integrations.maps.mapbox_service import MapboxService

    monkeypatch.setattr(settings, "OSM_PHOTON_API_URL", "http://photon.example.test:2322")
    monkeypatch.setattr(settings, "OSM_PHOTON_API_KEY", "photon-gateway-token")

    feature = {
        "geometry": {"coordinates": [85.1440, 25.6181]},
        "properties": {
            "osm_type": "W",
            "osm_id": 12345,
            "name": "Gandhi Maidan Chowk",
            "street": "Gandhi Maidan Road",
            "city": "Patna",
            "county": "Patna",
            "state": "Bihar",
            "postcode": "800001",
            "country": "India",
            "osm_key": "highway",
            "osm_value": "residential",
        },
    }
    response = SimpleNamespace(status_code=200, json=lambda: {"features": [feature]})
    client = SimpleNamespace(get=AsyncMock(return_value=response))
    monkeypatch.setattr(
        "backend.integrations.maps.mapbox_service._resolve_http_client",
        AsyncMock(return_value=client),
    )

    result = await MapboxService(token="").fallback_open_geocode(
        "Gandhi Maidan Chowk",
        proximity=(25.6180, 85.1440),
        limit=20,
    )

    assert len(result) == 1
    assert result[0]["id"] == "osm_w_12345"
    assert result[0]["place_type"] == "ROAD"
    assert result[0]["provider"] == "OPENSTREETMAP_PHOTON"
    assert result[0]["latitude"] == pytest.approx(25.6181)
    assert result[0]["longitude"] == pytest.approx(85.1440)
    assert result[0]["city"] == "Patna"
    assert result[0]["pincode"] == "800001"
    assert client.get.await_args.kwargs["headers"]["Authorization"] == "Bearer photon-gateway-token"


def test_map_provider_health_reports_each_osm_service_separately(monkeypatch):
    from backend.integrations.maps.provider import MapboxProvider

    monkeypatch.setattr(settings, "MAPBOX_PUBLIC_TOKEN", "pk.test_public_token")
    monkeypatch.setattr(settings, "MAPBOX_SECRET_TOKEN", "")
    monkeypatch.setattr(settings, "OSM_PHOTON_API_URL", "")
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "")
    monkeypatch.setattr(settings, "OSM_VECTOR_TILE_TEMPLATE", "")

    partial = MapboxProvider("pk.test_public_token").provider_health()
    assert partial["status"] == "PARTIAL"
    assert partial["checks"]["mapbox_basemap"] == "CONFIGURED"
    assert partial["checks"]["place_search"] == "CONFIGURED"
    assert partial["checks"]["vehicle_aware_routing"] == "MISSING_CONFIGURATION"
    assert partial["checks"]["vector_tiles"] == "OPTIONAL_NOT_CONFIGURED"

    monkeypatch.setattr(settings, "OSM_PHOTON_API_URL", "http://photon.internal:2322")
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "http://valhalla.internal:8002")
    monkeypatch.setattr(
        settings,
        "OSM_VECTOR_TILE_TEMPLATE",
        "https://tiles.example.test/india/{z}/{x}/{y}",
    )
    ready = MapboxProvider("pk.test_public_token").provider_health()
    assert ready["status"] == "READY"
    assert ready["checks"]["place_search"] == "CONFIGURED"
    assert ready["checks"]["vehicle_aware_routing"] == "CONFIGURED"
    assert ready["checks"]["vector_tiles"] == "CONFIGURED"



@pytest.mark.asyncio
async def test_legacy_route_endpoint_fails_closed_when_matching_osm_profile_is_unavailable(monkeypatch):
    from fastapi import HTTPException
    from backend.api.routes.location import get_route
    from backend.application.services.mapbox_modular_services import MapRoutingService

    async def no_vehicle_route(*args, **kwargs):
        assert kwargs["vehicle_class"] == "e_rickshaw"
        return {
            "success": False,
            "provider": "NO_ROAD_ROUTE",
            "points": [],
            "routes": [],
        }

    monkeypatch.setattr(MapRoutingService, "calculate_route", no_vehicle_route)
    with pytest.raises(HTTPException) as exc_info:
        await get_route(
            origin_lat=25.6180,
            origin_lng=85.1440,
            dest_lat=25.6200,
            dest_lng=85.1500,
            vehicle_class="E_RICKSHAW",
        )

    assert exc_info.value.status_code == 503
    assert "No straight-line route" in exc_info.value.detail


@pytest.mark.asyncio
async def test_legacy_route_endpoint_returns_only_the_matching_osm_vehicle_profile(monkeypatch):
    from backend.api.routes.location import get_route
    from backend.application.services.mapbox_modular_services import MapRoutingService

    expected = {
        "success": True,
        "provider": "VALHALLA_OSM_TWO_WHEELER",
        "vehicle_class": "two_wheeler",
        "distance_km": 2.4,
        "duration_minutes": 7.0,
        "polyline": "verified-osm-route",
        "points": [
            {"latitude": 25.6180, "longitude": 85.1440},
            {"latitude": 25.6200, "longitude": 85.1500},
        ],
        "steps": [],
        "routes": [],
        "attribution": "© OpenStreetMap contributors",
    }

    async def route_for_two_wheeler(*args, **kwargs):
        assert kwargs["vehicle_class"] == "two_wheeler"
        return expected

    monkeypatch.setattr(MapRoutingService, "calculate_route", route_for_two_wheeler)
    response = await get_route(
        origin_lat=25.6180,
        origin_lng=85.1440,
        dest_lat=25.6200,
        dest_lng=85.1500,
        vehicle_class="BIKE",
    )

    assert response["provider"] == "VALHALLA_OSM_TWO_WHEELER"
    assert response["vehicle_class"] == "two_wheeler"
    assert len(response["points"]) == 2
    assert response["attribution"] == "© OpenStreetMap contributors"



@pytest.mark.asyncio
async def test_valhalla_matrix_uses_vehicle_profile_and_preserves_unreachable_pairs(monkeypatch):
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "https://routing.example.test")
    monkeypatch.setattr(settings, "VALHALLA_API_KEY", "matrix-key")

    payload = {
        "sources_to_targets": {
            "durations": [[120.0, None], [240.0, 360.0]],
            "distances": [[1.2, None], [2.4, 3.6]],
        }
    }
    response = SimpleNamespace(status_code=200, json=lambda: payload)
    client = SimpleNamespace(post=AsyncMock(return_value=response))
    monkeypatch.setattr(
        "backend.integrations.maps.osm_routing_service._resolve_http_client",
        AsyncMock(return_value=client),
    )

    result = await ValhallaRoutingService().get_matrix(
        [(25.61, 85.14), (25.62, 85.15)],
        [(25.63, 85.16), (25.64, 85.17)],
        vehicle_class="E_RICKSHAW",
    )

    assert result["success"] is True
    assert result["provider"] == "VALHALLA_OSM_E_RICKSHAW"
    assert result["durations"] == [[120.0, None], [240.0, 360.0]]
    assert result["distances"] == [[1.2, None], [2.4, 3.6]]
    request = client.post.await_args.kwargs["json"]
    assert request["costing"] == "motor_scooter"
    assert request["costing_options"]["motor_scooter"]["top_speed"] == 35
    assert len(request["sources"]) == 2
    assert len(request["targets"]) == 2
    assert client.post.await_args.args[0] == "https://routing.example.test/sources_to_targets"


@pytest.mark.asyncio
async def test_valhalla_matrix_fails_closed_when_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "")
    result = await ValhallaRoutingService().get_matrix(
        [(25.61, 85.14)],
        [(25.62, 85.15)],
        vehicle_class="car",
    )
    assert result["success"] is False
    assert result["provider"] == "NO_ROAD_MATRIX"
    assert result["distances"] == []



@pytest.mark.asyncio
async def test_valhalla_isochrone_uses_e_rickshaw_profile_and_returns_road_polygon(monkeypatch):
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "https://routing.example.test")
    monkeypatch.setattr(settings, "VALHALLA_API_KEY", "isochrone-key")

    geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"contour": 15, "color": "00aaff", "metric": "time"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [85.14, 25.61],
                        [85.15, 25.61],
                        [85.15, 25.62],
                        [85.14, 25.61],
                    ]],
                },
            }
        ],
    }
    response = SimpleNamespace(status_code=200, json=lambda: geojson)
    client = SimpleNamespace(post=AsyncMock(return_value=response))
    monkeypatch.setattr(
        "backend.integrations.maps.osm_routing_service._resolve_http_client",
        AsyncMock(return_value=client),
    )

    result = await ValhallaRoutingService().get_isochrone(
        (25.61, 85.14),
        travel_time_minutes=15,
        vehicle_class="E_RICKSHAW",
    )

    assert result["success"] is True
    assert result["provider"] == "VALHALLA_OSM_E_RICKSHAW"
    assert result["travel_time_minutes"] == 15
    assert len(result["polygon"]) == 4
    assert result["attribution"] == "© OpenStreetMap contributors"
    payload = client.post.await_args.kwargs["json"]
    assert payload["costing"] == "motor_scooter"
    assert payload["costing_options"]["motor_scooter"]["top_speed"] == 35
    assert payload["contours"] == [{"time": 15.0, "color": "00aaff"}]
    assert payload["polygons"] is True
    assert client.post.await_args.args[0] == "https://routing.example.test/isochrone"


@pytest.mark.asyncio
async def test_valhalla_isochrone_fails_closed_without_circle_fallback(monkeypatch):
    monkeypatch.setattr(settings, "VALHALLA_BASE_URL", "")
    result = await ValhallaRoutingService().get_isochrone(
        (25.61, 85.14),
        travel_time_minutes=15,
        vehicle_class="e_rickshaw",
    )
    assert result["success"] is False
    assert result["provider"] == "NO_ROAD_ISOCHRONE"
    assert result["polygon"] == []
    assert result["features"] == []



@pytest.mark.asyncio
async def test_reverse_geocode_uses_configured_photon_when_mapbox_token_is_unavailable(monkeypatch):
    from backend.integrations.maps.mapbox_service import MapboxService

    monkeypatch.setattr(settings, "MAPBOX_PUBLIC_TOKEN", "")
    monkeypatch.setattr(settings, "MAPBOX_SECRET_TOKEN", "")
    monkeypatch.setattr(settings, "OSM_PHOTON_API_URL", "http://photon.internal:2322")
    monkeypatch.setattr(settings, "OSM_PHOTON_API_KEY", "photon-token")

    response = SimpleNamespace(
        status_code=200,
        json=lambda: {
            "features": [{
                "properties": {
                    "name": "Gandhi Maidan",
                    "street": "Gandhi Maidan Road",
                    "city": "Patna",
                    "state": "Bihar",
                    "postcode": "800001",
                    "country": "India",
                }
            }]
        },
    )
    client = SimpleNamespace(get=AsyncMock(return_value=response))
    monkeypatch.setattr(
        "backend.integrations.maps.mapbox_service._resolve_http_client",
        AsyncMock(return_value=client),
    )

    address = await MapboxService(token="").geocode_reverse(25.6180, 85.1440)

    assert address == "Gandhi Maidan, Gandhi Maidan Road, Patna, Bihar, 800001, India"
    assert client.get.await_args.args[0] == "http://photon.internal:2322/reverse"
    assert client.get.await_args.kwargs["params"] == {
        "lat": 25.6180,
        "lon": 85.1440,
        "lang": "en",
    }
    assert client.get.await_args.kwargs["headers"]["Authorization"] == "Bearer photon-token"
