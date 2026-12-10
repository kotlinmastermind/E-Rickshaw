"""Tests for the Survey of India 79-subdistrict display-only reference layer."""
import base64
import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest
from fastapi import HTTPException
from shapely.geometry import shape

from backend.api.routes.location import (
    _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64,
    get_bihar_subdistrict_display_boundaries,
)

EXPECTED_BY_DISTRICT = {
    "219": ("Saran", {f"{code:05d}" for code in range(1248, 1268)}),
    "220": ("Vaishali", {f"{code:05d}" for code in range(1268, 1284)}),
    "221": ("Samastipur", {f"{code:05d}" for code in range(1284, 1304)}),
    "230": ("Patna", {f"{code:05d}" for code in range(1398, 1421)}),
}
EXPECTED_CODES = set().union(*(codes for _, codes in EXPECTED_BY_DISTRICT.values()))


@pytest.mark.asyncio
async def test_bihar_subdistrict_endpoint_returns_79_display_only_features():
    response = await get_bihar_subdistrict_display_boundaries()

    assert response.media_type == "application/geo+json"
    assert response.headers["X-Geo-Reference-Only"] == "true"
    assert response.headers["X-Operational-Use-Allowed"] == "false"
    assert "max-age=86400" in response.headers["Cache-Control"]

    document = json.loads(response.body)
    metadata = document["source_metadata"]
    assert document["type"] == "FeatureCollection"
    assert metadata["target_crs"] == "EPSG:4326"
    assert metadata["coordinate_order"] == "longitude, latitude"
    assert metadata["district_count"] == 4
    assert metadata["source_archive_bytes"] == 202548037
    assert metadata["source_layer_total_record_count"] == 6668
    assert metadata["subdistrict_counts_by_district_lgd"] == {"219": 20, "220": 16, "221": 20, "230": 23}
    assert metadata["subdistrict_count"] == 79
    assert metadata["operational_use_allowed"] is False
    assert metadata["geometry_processing"] == (
        "Reprojection only; no simplification, clipping, snapping, or geometry repair."
    )
    assert metadata["source_archive_sha256"] == (
        "1712d555e8dfcc6fc976deaecf3754a41b46171d14a2fba1368e197110ee9bf3"
    )
    assert "complete official download SHA-256 matches it" in metadata["provenance_limitations"]

    features = document["features"]
    assert len(features) == 79
    seen = set()
    counts = Counter()
    geometry_type_counts = Counter()
    interior_ring_count = 0

    for feature in features:
        properties = feature["properties"]
        code = properties["subdistrict_lgd"]
        district_code = properties["district_lgd"]
        expected_name, expected_district_codes = EXPECTED_BY_DISTRICT[district_code]

        assert code in expected_district_codes
        assert code not in seen
        seen.add(code)
        counts[district_code] += 1
        assert properties["district"] == expected_name
        assert properties["state"] == "Bihar"
        assert properties["state_lgd"] == "10"
        assert properties["operational_use_allowed"] is False
        assert properties["subdistrict_type"] is None
        assert properties["subdistrict_type_status"] == "NOT_SPECIFIED_IN_SOURCE"

        geometry = shape(feature["geometry"])
        assert geometry.is_valid
        assert geometry.geom_type in ("Polygon", "MultiPolygon")
        geometry_type_counts[geometry.geom_type] += 1
        polygons = list(geometry.geoms) if geometry.geom_type == "MultiPolygon" else [geometry]
        interior_ring_count += sum(len(polygon.interiors) for polygon in polygons)
        west, south, east, north = geometry.bounds
        assert 80 <= west <= east <= 90
        assert 20 <= south <= north <= 30

    assert seen == EXPECTED_CODES
    assert dict(counts) == {"219": 20, "220": 16, "221": 20, "230": 23}
    assert geometry_type_counts == {"Polygon": 70, "MultiPolygon": 9}
    assert interior_ring_count > 0

    west, south, east, north = document["bbox"]
    assert 84 <= west < east <= 87
    assert 25 <= south < north <= 27


@pytest.mark.asyncio
async def test_bihar_subdistrict_endpoint_fails_closed_when_runtime_asset_is_corrupt(monkeypatch, tmp_path):
    corrupt_asset = tmp_path / "corrupt.geojson.gz.b64"
    corrupt_asset.write_text("not valid base64!", encoding="ascii")
    monkeypatch.setattr(
        "backend.api.routes.location._BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64",
        corrupt_asset,
    )

    with pytest.raises(HTTPException) as exc:
        await get_bihar_subdistrict_display_boundaries()

    assert exc.value.status_code == 503


def test_bihar_subdistrict_runtime_asset_checksum_and_feature_identity_are_pinned():
    assert _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64.is_file()
    encoded = _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64.read_text(encoding="ascii")
    assert len(encoded) == 898132
    assert hashlib.sha256(encoded.encode("ascii")).hexdigest() == (
        "399b0eb82b3ef4c3e9efb285cf50c0fd41a32f80d4ee535c69a758a3f0401199"
    )

    compressed = base64.b64decode(encoded, validate=True)
    assert len(compressed) == 673599
    assert hashlib.sha256(compressed).hexdigest() == (
        "7c6fbdc0b493386465181410905b995ea3dafb282417c44fa081c49a61e589cf"
    )
    raw = gzip.decompress(compressed)
    document = json.loads(raw)
    assert len(document["features"]) == 79
    assert {f["properties"]["subdistrict_lgd"] for f in document["features"]} == EXPECTED_CODES


def test_admin_map_validates_and_draws_subdistricts_only_at_local_zoom():
    html_path = Path(__file__).resolve().parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    assert "renderBiharSubdistrictBoundaries();" in html
    assert "STATE.map.on('zoomend', loadSubdistrictReferenceAtLocalZoom)" in html
    assert "STATE.map.getZoom() < 7" in html
    assert "/api/v1/location/bihar/subdistrict-boundaries?v=1" in html
    assert "subdistrict_count !== 79" in html
    assert "soi-bihar-subdistricts-outline" in html
    assert "minzoom: 7" in html
    assert "NOT_SPECIFIED_IN_SOURCE" in html
    assert "operational_use_allowed" in html
    assert "Subdistrict boundary · zoomed view" in html
    assert "79 subdistricts (4 districts)" in html
    assert "serviceability, booking, fares, dispatch or geofence activation" in html

    report_path = Path(__file__).resolve().parents[2] / "data" / "geofences" / "bihar" / "soi_subdistrict_display" / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "VALIDATED_DISPLAY_ONLY_REFERENCE"
    assert report["subdistrict_count"] == 79
    assert report["geometry_types_epsg4326"] == {"MultiPolygon": 9, "Polygon": 70}
    assert all(item["positive_area_overlap_pairs"] == 0 for item in report["districts"].values())
    assert all(item["union_parent_symmetric_difference_area_m2"] == 0.0 for item in report["districts"].values())
    assert all(item["all_subdistricts_within_parent"] for item in report["districts"].values())
