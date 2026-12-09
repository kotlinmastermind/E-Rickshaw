import json
from pathlib import Path

from shapely.geometry import shape

from backend.application.services.admin_governance_service import AdminGovernanceService


SOURCE = Path(__file__).parents[2] / "data" / "geofences" / "bihar" / "bihar_four_districts.geojson"
EXPECTED = {
    "VAISHALI": "220",
    "PATNA": "230",
    "SAMASTIPUR": "221",
    "SARAN": "219",
}


def test_nic_bihar_district_source_preserves_four_valid_epsg4326_polygons():
    payload = json.loads(SOURCE.read_text(encoding="utf-8"))
    assert payload["type"] == "FeatureCollection"
    assert len(payload["features"]) == 4

    found = {}
    for feature in payload["features"]:
        properties = feature["properties"]
        name = properties["DISTRICT"]
        found[name] = properties["DIST_CODE"]
        assert properties["ST_CODE"] == "10"
        assert feature["geometry"]["type"] == "Polygon"
        polygon = shape(feature["geometry"])
        assert polygon.is_valid
        assert not polygon.is_empty
        ring = feature["geometry"]["coordinates"][0]
        points = [{"lat": lat, "lng": lng} for lng, lat in ring]
        validated = AdminGovernanceService._validate_coordinate_list(points)
        assert len(validated) > 200

    assert found == EXPECTED


def test_polygon_overlap_check_allows_shared_edges_but_blocks_area_overlap():
    left = [
        {"lat": 0.0, "lng": 0.0},
        {"lat": 1.0, "lng": 0.0},
        {"lat": 1.0, "lng": 1.0},
        {"lat": 0.0, "lng": 1.0},
    ]
    adjacent = [
        {"lat": 0.0, "lng": 1.0},
        {"lat": 1.0, "lng": 1.0},
        {"lat": 1.0, "lng": 2.0},
        {"lat": 0.0, "lng": 2.0},
    ]
    overlapping = [
        {"lat": 0.5, "lng": 0.5},
        {"lat": 1.5, "lng": 0.5},
        {"lat": 1.5, "lng": 1.5},
        {"lat": 0.5, "lng": 1.5},
    ]
    assert AdminGovernanceService.polygons_overlap(left, adjacent) is False
    assert AdminGovernanceService.polygons_overlap(left, overlapping) is True


def test_nic_bihar_source_overlap_slivers_are_detected_and_not_silently_ignored():
    payload = json.loads(SOURCE.read_text(encoding="utf-8"))
    polygons = {}
    for feature in payload["features"]:
        ring = feature["geometry"]["coordinates"][0]
        polygons[feature["properties"]["DISTRICT"]] = [
            {"lat": lat, "lng": lng} for lng, lat in ring
        ]

    expected_overlaps = {
        frozenset(("SAMASTIPUR", "VAISHALI")),
        frozenset(("SAMASTIPUR", "PATNA")),
        frozenset(("SARAN", "VAISHALI")),
        frozenset(("SARAN", "PATNA")),
        frozenset(("VAISHALI", "PATNA")),
    }
    detected_overlaps = {
        frozenset((left, right))
        for index, left in enumerate(polygons)
        for right in list(polygons)[index + 1:]
        if AdminGovernanceService.polygons_overlap(polygons[left], polygons[right])
    }
    assert detected_overlaps == expected_overlaps
