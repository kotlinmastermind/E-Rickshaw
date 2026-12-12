import pytest
from fastapi import HTTPException
from shapely.geometry import Polygon

from backend.application.services.route_area_index import IndexedArea, OperationalAreaRef, RouteAreaIndex


def _area(area_id: str, city: str, min_lng: float, max_lng: float) -> IndexedArea:
    geometry = Polygon([
        (min_lng, 25.0),
        (max_lng, 25.0),
        (max_lng, 26.0),
        (min_lng, 26.0),
        (min_lng, 25.0),
    ])
    return IndexedArea(
        id=area_id,
        name=f"{city} District",
        city_code=city,
        state_code="BR",
        district_code=city,
        district_name=city.title(),
        is_active=True,
        workflow_status="ACTIVE",
        geometry=geometry,
        zone=OperationalAreaRef(
            id=area_id,
            name=f"{city} District",
            city_code=city,
            state_code="BR",
            is_active=True,
            workflow_status="ACTIVE",
            max_trip_distance_km=1000.0,
            allow_cross_area_trips=True,
            allow_inter_city_trips=True,
            allow_inter_state_trips=True,
            outside_destination_policy="DENY",
            max_outside_drop_distance_km=None,
        ),
    )


def _index() -> RouteAreaIndex:
    areas = [_area("vaishali", "VAISHALI", 85.0, 85.5), _area("patna", "PATNA", 85.5, 86.0)]
    geometries = [item.geometry for item in areas]
    from shapely.strtree import STRtree
    return RouteAreaIndex(
        cache_key=(),
        loaded_at=0.0,
        active=areas,
        inactive=[],
        active_tree=STRtree(geometries),
        inactive_tree=None,
        active_geometries=geometries,
        inactive_geometries=[],
    )


def test_route_segmentation_assigns_each_kilometre_to_the_district_it_crosses():
    route_index = _index()
    segments = route_index.split_route(
        points=[
            {"latitude": 25.5, "longitude": 85.1},
            {"latitude": 25.5, "longitude": 85.9},
        ],
        route_distance_km=40.0,
        duration_minutes=80.0,
    )

    assert [segment["district_code"] for segment in segments] == ["VAISHALI", "PATNA"]
    assert [segment["distance_km"] for segment in segments] == pytest.approx([20.0, 20.0], abs=0.00001)
    assert [segment["duration_minutes"] for segment in segments] == pytest.approx([40.0, 40.0], abs=0.0001)
    assert sum(segment["distance_km"] for segment in segments) == pytest.approx(40.0, abs=0.00001)


def test_route_segmentation_rejects_uncovered_route_gaps():
    route_index = _index()
    with pytest.raises(HTTPException) as exc:
        route_index.split_route(
            points=[
                {"latitude": 25.5, "longitude": 85.1},
                {"latitude": 25.5, "longitude": 86.5},
            ],
            route_distance_km=60.0,
            duration_minutes=90.0,
        )
    assert exc.value.status_code == 409
    assert "leaves configured district booking coverage" in exc.value.detail


def test_route_segmentation_assigns_shared_border_tie_to_one_area_without_double_counting():
    route_index = _index()
    segments = route_index.split_route(
        points=[
            {"latitude": 25.5, "longitude": 85.5},
            {"latitude": 25.6, "longitude": 85.5},
        ],
        route_distance_km=10.0,
        duration_minutes=20.0,
    )
    assert len(segments) == 1
    assert segments[0]["district_code"] == "PATNA"
    assert segments[0]["distance_km"] == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_route_area_index_batches_load_offloads_build_and_caches_geometry(db_session):
    import json
    from datetime import datetime, timezone
    from backend.application.services.route_area_index import (
        get_cached_route_area_index,
        get_route_area_index,
        invalidate_route_area_index_cache,
    )
    from backend.domain.models import GeofenceZone

    invalidate_route_area_index_cache()
    now = datetime.now(timezone.utc)
    z1 = GeofenceZone(
        id="zone-vaishali-batch",
        name="Vaishali Batch",
        zone_type="SERVICE_AREA",
        city_code="HAJIPUR_BATCH",
        state_code="BR",
        is_active=True,
        workflow_status="ACTIVE",
        updated_at=now,
        coordinates_json=json.dumps({
            "type": "Polygon",
            "coordinates": [[[72.0, 20.2], [72.2, 20.2], [72.2, 20.4], [72.0, 20.4], [72.0, 20.2]]],
        }),
    )
    z2 = GeofenceZone(
        id="zone-patna-batch",
        name="Patna Batch",
        zone_type="SERVICE_AREA",
        city_code="PATNA_BATCH",
        state_code="BR",
        is_active=True,
        workflow_status="ACTIVE",
        updated_at=now,
        coordinates_json=json.dumps({
            "type": "Polygon",
            "coordinates": [[[72.0, 20.0], [72.2, 20.0], [72.2, 20.2], [72.0, 20.2], [72.0, 20.0]]],
        }),
    )
    db_session.add_all([z1, z2])
    await db_session.commit()

    index = await get_route_area_index(db_session)
    assert any(area.id == z1.id for area in index.active)
    assert any(area.id == z2.id for area in index.active)
    assert get_cached_route_area_index() is index
    cached_poly = index.cached_geometry_for(z1.id, z1.updated_at)
    assert cached_poly is not None
    assert index.cached_geometry_for(z1.id, "stale-timestamp") is None
    invalidate_route_area_index_cache()
