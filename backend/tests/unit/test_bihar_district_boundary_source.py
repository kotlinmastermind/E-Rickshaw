import json
import math
from pathlib import Path

import pytest
from shapely.geometry import Polygon, shape

from scripts.validate_bihar_district_boundaries import (
    MAX_POLYGON_VERTICES,
    _validate_polygon_vertex_limit,
)

from backend.application.services.admin_governance_service import AdminGovernanceService


SOURCE = Path(__file__).parents[2] / "data" / "geofences" / "bihar" / "bihar_four_districts.geojson"
EXPECTED = {
    "VAISHALI": "220",
    "PATNA": "230",
    "SAMASTIPUR": "221",
    "SARAN": "219",
}


def test_boundary_vertex_limit_counts_exterior_and_interior_rings():
    exterior = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0), (0.0, 0.0)]
    unique_hole_points = MAX_POLYGON_VERTICES - len(exterior)
    hole = [
        (
            5.0 + math.cos(2.0 * math.pi * index / unique_hole_points),
            5.0 + math.sin(2.0 * math.pi * index / unique_hole_points),
        )
        for index in range(unique_hole_points)
    ]
    hole.append(hole[0])
    polygon = Polygon(exterior, [hole])

    assert polygon.is_valid
    assert len(polygon.exterior.coords) < MAX_POLYGON_VERTICES
    assert len(polygon.interiors[0].coords) < MAX_POLYGON_VERTICES
    assert len(polygon.exterior.coords) + len(polygon.interiors[0].coords) == MAX_POLYGON_VERTICES + 1

    with pytest.raises(ValueError, match="across exterior and interior rings"):
        _validate_polygon_vertex_limit("TEST_DISTRICT", polygon)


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


def test_reproducible_geodesic_boundary_report_matches_committed_artifact():
    import subprocess
    import sys

    validator = Path(__file__).parents[3] / "scripts" / "validate_bihar_district_boundaries.py"
    result = subprocess.run(
        [sys.executable, str(validator), "--check"],
        cwd=Path(__file__).parents[3],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "positive-area overlaps: 5" in result.stdout


def test_validation_report_records_exact_source_checksum_and_geodesic_blockers():
    import hashlib

    report_path = SOURCE.with_name("validation_report.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["source_sha256"] == hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    assert report["spatial_reference"] == "EPSG:4326"
    assert "WGS84 ellipsoidal geodesic" in report["measurement"]
    assert report["status"] == "BLOCKED_PENDING_TOPOLOGY_REVIEW"
    assert len(report["positive_area_overlap_pairs"]) == 5
    assert all(item["overlap_area_m2"] > 0 for item in report["positive_area_overlap_pairs"])
    for district in report["districts"].values():
        assert district["vertices"] == district["exterior_vertices"] + district["interior_vertices"]
        assert district["interior_rings"] >= 0
