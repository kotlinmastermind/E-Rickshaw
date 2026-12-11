import json
import math

import pytest
from shapely.geometry import shape

from backend.application.services.admin_advanced_service import AdminAdvancedService
from backend.application.services.admin_governance_service import AdminGovernanceService
from backend.application.services.geofence_geometry import (
    parse_stored_geometry,
    point_is_inside,
    validate_boundary_input,
)
from backend.application.services.service_area_service import ServiceAreaService
from backend.domain.models import GeofenceZone


def _polygon_with_hole():
    return {
        "type": "Polygon",
        "coordinates": [
            [
                [85.0, 25.0],
                [86.0, 25.0],
                [86.0, 26.0],
                [85.0, 26.0],
                [85.0, 25.0],
            ],
            [
                [85.4, 25.4],
                [85.6, 25.4],
                [85.6, 25.6],
                [85.4, 25.6],
                [85.4, 25.4],
            ],
        ],
    }


def _multipolygon_with_gap():
    return {
        "type": "MultiPolygon",
        "coordinates": [
            [[[85.0, 25.0], [85.2, 25.0], [85.2, 25.2], [85.0, 25.2], [85.0, 25.0]]],
            [[[85.8, 25.0], [86.0, 25.0], [86.0, 25.2], [85.8, 25.2], [85.8, 25.0]]],
        ],
    }


def test_legacy_coordinate_ring_remains_backward_compatible():
    normalized, geometry = validate_boundary_input([
        {"lat": 25.0, "lng": 85.0},
        {"lat": 25.0, "lng": 85.2},
        {"lat": 25.2, "lng": 85.2},
        {"lat": 25.2, "lng": 85.0},
    ])
    assert isinstance(normalized, list)
    assert geometry.geom_type == "Polygon"
    assert geometry.is_valid
    assert point_is_inside(25.1, 85.1, geometry)


def test_geojson_polygon_preserves_holes_and_hole_membership():
    normalized, geometry = validate_boundary_input(_polygon_with_hole())
    assert normalized["type"] == "Polygon"
    assert geometry.geom_type == "Polygon"
    assert len(geometry.interiors) == 1
    assert point_is_inside(25.2, 85.2, geometry)
    assert not point_is_inside(25.5, 85.5, geometry)
    assert AdminAdvancedService.is_point_in_polygon(25.5, 85.5, geometry) is False


def test_geojson_multipolygon_preserves_disconnected_components():
    normalized, geometry = validate_boundary_input(_multipolygon_with_gap())
    assert normalized["type"] == "MultiPolygon"
    assert geometry.geom_type == "MultiPolygon"
    assert len(geometry.geoms) == 2
    assert point_is_inside(25.1, 85.1, geometry)
    assert point_is_inside(25.1, 85.9, geometry)
    assert not point_is_inside(25.1, 85.5, geometry)
    assert AdminAdvancedService.is_point_in_polygon(25.1, 85.9, geometry)


def test_service_area_parser_returns_geojson_geometry_without_flattening():
    zone = GeofenceZone(
        name="Multi-part GIS candidate",
        zone_type="SERVICE_AREA",
        city_code="TEST_CITY",
        coordinates_json=json.dumps(_multipolygon_with_gap()),
        is_active=False,
        workflow_status="DRAFT",
    )
    parsed = ServiceAreaService._polygon(zone)
    assert parsed is not None
    assert parsed.geom_type == "MultiPolygon"
    assert len(parsed.geoms) == 2


def test_stored_geojson_parser_preserves_polygon_holes():
    geometry = parse_stored_geometry(json.dumps(_polygon_with_hole()))
    assert geometry.geom_type == "Polygon"
    assert len(geometry.interiors) == 1


def test_overlap_preview_logic_supports_multipolygon_and_shared_edges():
    left = _multipolygon_with_gap()
    adjacent = {
        "type": "Polygon",
        "coordinates": [[[85.2, 25.0], [85.4, 25.0], [85.4, 25.2], [85.2, 25.2], [85.2, 25.0]]],
    }
    overlapping = {
        "type": "Polygon",
        "coordinates": [[[85.1, 25.1], [85.3, 25.1], [85.3, 25.3], [85.1, 25.3], [85.1, 25.1]]],
    }
    assert AdminGovernanceService.polygons_overlap(left, adjacent) is False
    assert AdminGovernanceService.polygons_overlap(left, overlapping) is True


def test_polygon_and_multipolygon_validation_rejects_unclosed_rings():
    unclosed = {
        "type": "Polygon",
        "coordinates": [[[85.0, 25.0], [86.0, 25.0], [86.0, 26.0], [85.0, 26.0]]],
    }
    with pytest.raises(ValueError, match="explicitly closed"):
        validate_boundary_input(unclosed)


def test_polygon_validation_rejects_self_intersection_without_repair():
    bow_tie = {
        "type": "Polygon",
        "coordinates": [[[85.0, 25.0], [86.0, 26.0], [85.0, 26.0], [86.0, 25.0], [85.0, 25.0]]],
    }
    with pytest.raises(ValueError, match="valid, non-empty, and non-self-intersecting"):
        validate_boundary_input(bow_tie)


def test_multipolygon_validation_rejects_overlapping_components():
    overlapping_parts = {
        "type": "MultiPolygon",
        "coordinates": [
            [[[85.0, 25.0], [85.4, 25.0], [85.4, 25.4], [85.0, 25.4], [85.0, 25.0]]],
            [[[85.2, 25.2], [85.6, 25.2], [85.6, 25.6], [85.2, 25.6], [85.2, 25.2]]],
        ],
    }
    with pytest.raises(ValueError, match="valid, non-empty"):
        validate_boundary_input(overlapping_parts)


def test_polygon_validation_checks_every_interior_ring_vertex_and_total_limit():
    outer = [[85.0, 25.0], [86.0, 25.0], [86.0, 26.0], [85.0, 26.0], [85.0, 25.0]]
    # More than the hard cap even though the exterior ring itself is small.
    interior = [[85.4 + (i % 2) * 0.00001, 25.4 + (i % 3) * 0.00001] for i in range(10001)]
    interior.append(interior[0])
    geometry = {"type": "Polygon", "coordinates": [outer, interior]}
    with pytest.raises(ValueError, match="10,000-vertex limit"):
        validate_boundary_input(geometry)


def test_polygon_validation_rejects_non_finite_and_out_of_range_coordinates():
    invalid = {
        "type": "Polygon",
        "coordinates": [[[85.0, 25.0], [181.0, 25.0], [86.0, 26.0], [85.0, 25.0]]],
    }
    with pytest.raises(ValueError, match="valid longitude/latitude"):
        validate_boundary_input(invalid)


@pytest.mark.asyncio
async def test_admin_saves_multipolygon_service_area_as_draft_without_flattening(db_session):
    import uuid
    from backend.application.services.admin_governance_service import AdminGovernanceService
    from backend.domain.models import MultiCityOperatingConfig, User

    suffix = uuid.uuid4().hex[:12]
    admin = User(
        phone_number=f"+9198{suffix}",
        full_name="GeoJSON Boundary Admin",
        role="admin",
        is_active=True,
        is_verified=True,
    )
    city = MultiCityOperatingConfig(
        city_code="GEOJSON_TEST_CITY",
        city_name="GeoJSON Test City",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    db_session.add_all([admin, city])
    await db_session.flush()

    multipolygon = {
        "type": "MultiPolygon",
        "coordinates": [
            [[[85.0, 25.0], [85.2, 25.0], [85.2, 25.2], [85.0, 25.2], [85.0, 25.0]]],
            [[[85.8, 25.0], [86.0, 25.0], [86.0, 25.2], [85.8, 25.2], [85.8, 25.0]]],
        ],
    }
    service = AdminGovernanceService(db_session)
    result = await service.save_geofence(
        admin.id,
        None,
        {
            "name": "GeoJSON multi-part service area",
            "zone_type": "SERVICE_AREA",
            "city_code": city.city_code,
            "coordinates": multipolygon,
            "surge_multiplier": 1.0,
            "is_active": False,
        },
        commit=False,
    )

    stored = await db_session.get(GeofenceZone, result["id"])
    assert stored is not None
    assert stored.is_active is False
    assert stored.workflow_status == "DRAFT"
    stored_json = json.loads(stored.coordinates_json)
    assert stored_json["type"] == "MultiPolygon"
    assert len(stored_json["coordinates"]) == 2
    assert result["geometry_type"] == "MultiPolygon"
    assert result["geometry"]["type"] == "MultiPolygon"

    # National directory calls stay metadata-only; selected geometry is
    # explicitly fetched in a small, bounded page or via the detail endpoint.
    listed = await service.list_geofences()
    item = next(zone for zone in listed if zone["id"] == result["id"])
    assert item["coordinates"] == []
    assert item["geometry"] is None

    detailed = await service.list_geofences(include_geometry=True, limit=25)
    detailed_item = next(zone for zone in detailed if zone["id"] == result["id"])
    assert detailed_item["coordinates"]["type"] == "MultiPolygon"
    assert detailed_item["geometry"]["type"] == "MultiPolygon"

    from fastapi import HTTPException
    with pytest.raises(HTTPException) as too_many:
        await service.list_geofences(include_geometry=True, limit=26)
    assert too_many.value.status_code == 422


@pytest.mark.asyncio
async def test_direct_advanced_geofence_creation_cannot_bypass_service_area_approval(db_session):
    from fastapi import HTTPException
    from backend.application.services.admin_advanced_service import AdminAdvancedService

    with pytest.raises(HTTPException) as error:
        await AdminAdvancedService.create_geofence(
            session=db_session,
            name="Direct activation bypass",
            zone_type="SERVICE_AREA",
            coordinates=_multipolygon_with_gap(),
            city_code="PATNA",
        )
    assert error.value.status_code == 409
    assert "audited Admin Draft" in error.value.detail



@pytest.mark.asyncio
async def test_mapbox_geofence_events_respect_holes_and_multipolygon_gaps():
    from backend.application.services.mapbox_modular_services import GeofenceService

    class _Scalars:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _Result:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return _Scalars(self._rows)

    class _Session:
        def __init__(self, rows):
            self.rows = rows
            self.added = []
            self.commits = 0

        async def execute(self, _statement):
            return _Result(self.rows)

        def add(self, value):
            self.added.append(value)

        async def commit(self):
            self.commits += 1

    hole_zone = GeofenceZone(
        id="geo-hole-zone",
        name="Polygon with exclusion hole",
        zone_type="SERVICE_AREA",
        city_code="GEOJSON_TEST",
        coordinates_json=json.dumps(_polygon_with_hole()),
        is_active=True,
        workflow_status="ACTIVE",
    )
    session = _Session([hole_zone])

    # Inside the interior ring is outside the service polygon and must not
    # emit a geofence event.
    hole_events = await GeofenceService.evaluate_geofences(
        session, "driver-hole", 25.5, 85.5
    )
    assert hole_events == []
    assert session.added == []
    assert session.commits == 0

    # A point on valid service land is detected and persisted.
    land_events = await GeofenceService.evaluate_geofences(
        session, "driver-land", 25.2, 85.2
    )
    assert len(land_events) == 1
    assert land_events[0]["zone_id"] == "geo-hole-zone"
    assert session.commits == 1


@pytest.mark.asyncio
async def test_mapbox_geofence_events_fail_closed_on_invalid_active_geojson():
    from fastapi import HTTPException
    from backend.application.services.mapbox_modular_services import GeofenceService

    class _Scalars:
        def all(self):
            return [GeofenceZone(
                id="geo-invalid-zone",
                name="Invalid active area",
                zone_type="SERVICE_AREA",
                city_code="GEOJSON_TEST",
                coordinates_json='{"type":"Polygon","coordinates":[[[85,25],[86,26],[85,26],[86,25],[85,25]]]}',
                is_active=True,
                workflow_status="ACTIVE",
            )]

    class _Result:
        def scalars(self):
            return _Scalars()

    class _Session:
        async def execute(self, _statement):
            return _Result()

    with pytest.raises(HTTPException) as error:
        await GeofenceService.evaluate_geofences(_Session(), "driver-invalid", 25.1, 85.1)
    assert error.value.status_code == 503

def test_legacy_location_api_coordinate_ring_uses_longitude_latitude_order():
    normalized, geometry = validate_boundary_input([
        [85.0, 25.0],
        [85.2, 25.0],
        [85.2, 25.2],
        [85.0, 25.2],
    ])
    assert normalized[0] == {"lat": 25.0, "lng": 85.0}
    assert geometry.bounds == (85.0, 25.0, 85.2, 25.2)
    assert point_is_inside(25.1, 85.1, geometry)
