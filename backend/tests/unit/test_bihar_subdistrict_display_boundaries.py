"""Tests for all 534 Survey of India Bihar subdistrict display references."""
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
    _BIHAR_SUBDISTRICT_CODES_BY_DISTRICT,
    _BIHAR_SUBDISTRICT_COUNTS_BY_DISTRICT,
    _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64_PARTS,
    _BIHAR_SUBDISTRICT_NAMES_BY_DISTRICT,
    get_bihar_subdistrict_display_boundaries,
)

EXPECTED_CODES = set().union(*_BIHAR_SUBDISTRICT_CODES_BY_DISTRICT.values())


@pytest.mark.asyncio
async def test_bihar_subdistrict_endpoint_returns_all_534_display_only_features():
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
    assert metadata["district_count"] == 38
    assert metadata["source_archive_bytes"] == 202548037
    assert metadata["source_layer_total_record_count"] == 6668
    assert metadata["subdistrict_counts_by_district_lgd"] == _BIHAR_SUBDISTRICT_COUNTS_BY_DISTRICT
    assert metadata["district_names_by_lgd"] == _BIHAR_SUBDISTRICT_NAMES_BY_DISTRICT
    assert metadata["subdistrict_count"] == 534
    assert metadata["operational_use_allowed"] is False
    assert metadata["geometry_processing"] == (
        "Reprojection only; no simplification, clipping, snapping, or geometry repair."
    )
    assert metadata["source_archive_sha256"] == (
        "1712d555e8dfcc6fc976deaecf3754a41b46171d14a2fba1368e197110ee9bf3"
    )
    assert "complete official download SHA-256 matches it" in metadata["provenance_limitations"]

    features = document["features"]
    assert len(features) == 534
    seen = set()
    counts = Counter()
    geometry_type_counts = Counter()
    interior_ring_count = 0

    for feature in features:
        properties = feature["properties"]
        code = properties["subdistrict_lgd"]
        district_code = properties["district_lgd"]
        expected_district_codes = _BIHAR_SUBDISTRICT_CODES_BY_DISTRICT[district_code]

        assert code in expected_district_codes
        assert code not in seen
        seen.add(code)
        counts[district_code] += 1
        assert properties["district"] == _BIHAR_SUBDISTRICT_NAMES_BY_DISTRICT[district_code]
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
    assert dict(counts) == _BIHAR_SUBDISTRICT_COUNTS_BY_DISTRICT
    assert sum(counts.values()) == 534
    assert geometry_type_counts == {"Polygon": 479, "MultiPolygon": 55}
    assert interior_ring_count > 0

    west, south, east, north = document["bbox"]
    assert 83 <= west < east <= 89
    assert 24 <= south < north <= 28


@pytest.mark.asyncio
async def test_bihar_subdistrict_endpoint_fails_closed_when_runtime_asset_is_corrupt(monkeypatch, tmp_path):
    corrupt_asset = tmp_path / "corrupt.geojson.gz.b64.part-01"
    corrupt_asset.write_text("not valid base64!", encoding="ascii")
    monkeypatch.setattr(
        "backend.api.routes.location._BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64_PARTS",
        (corrupt_asset,),
    )

    with pytest.raises(HTTPException) as exc:
        await get_bihar_subdistrict_display_boundaries()

    assert exc.value.status_code == 503


def test_bihar_subdistrict_runtime_asset_checksum_and_feature_identity_are_pinned():
    assert len(_BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64_PARTS) == 9
    assert all(path.is_file() for path in _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64_PARTS)
    encoded = "".join(
        path.read_text(encoding="ascii").strip()
        for path in _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64_PARTS
    )
    assert len(encoded) == 8042924
    assert hashlib.sha256(encoded.encode("ascii")).hexdigest() == (
        "c8301ffb96d4501f14528a42720787ed431b6b61e0402558fa4b9e066f577bcf"
    )
    assert all(path.stat().st_size <= 1_000_000 for path in _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_B64_PARTS)

    compressed = base64.b64decode(encoded, validate=True)
    assert len(compressed) == 6032192
    assert hashlib.sha256(compressed).hexdigest() == (
        "0a03d56da7df4dc8db45bd488a6d7106a0a732cb6418c92aabd21b2f891672e0"
    )
    raw = gzip.decompress(compressed)
    document = json.loads(raw)
    assert len(document["features"]) == 534
    assert {f["properties"]["subdistrict_lgd"] for f in document["features"]} == EXPECTED_CODES




def test_admin_spa_contains_no_seeded_demo_records_or_delhi_corridor_shortcuts():
    html_path = Path(__file__).resolve().parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    forbidden_demo_values = (
        "Delhi NCR Corridor",
        "Anand Vihar",
        "Preet Vihar",
        "Connaught Place",
        "Mayur Vihar",
        "Noida Sec 62",
        "Pilot Ramesh Kumar",
        "TRP-9812",
        "+91 98112 34567",
        "DL-0420190082910",
        "Monsoon Surge Bonus",
        "42 Delivered",
        "88 Delivered",
        "IGI Airport Terminal 3 Hub",
        "DLF Cyber City Tech Park",
        "KNOWN_GEOFENCE_PRESETS",
        "setGeofencePreset(",
    )
    for value in forbidden_demo_values:
        assert value not in html, f"Hard-coded demo value remains in Admin SPA: {value}"

    assert 'id="drawer-trip-card" class="glass-card p-3 rounded-xl space-y-2.5 hidden"' in html
    assert 'id="stat-online-drivers" class="text-xl font-extrabold text-white font-mono">—</h3>' in html
    assert 'id="stat-active-rides" class="text-xl font-extrabold text-white font-mono">—</h3>' in html
    assert '<option value="ALL" selected>All Statuses</option>' in html
    assert 'id="notif-title"' in html and 'value="⚡ Monsoon Surge Bonus' not in html
    assert "No title entered yet" in html
    assert "No message entered yet" in html

def test_admin_map_validates_and_draws_all_bihar_subdistricts_only_at_local_zoom():
    html_path = Path(__file__).resolve().parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    assert "renderBiharSubdistrictBoundaries();" in html
    assert "STATE.map.on('zoomend', loadSubdistrictReferenceAtLocalZoom)" in html
    assert "STATE.map.getZoom() < 7" in html
    assert "/api/v1/location/bihar/subdistrict-boundaries?v=2" in html
    assert "cache: 'no-store'" in html
    assert "metadata?.district_count !== 38" in html
    assert "metadata?.subdistrict_count !== 534" in html
    assert "document.features.length !== 534" in html
    assert "soi-bihar-subdistricts-outline" in html
    assert "minzoom: 7" in html
    assert "minzoom: 9.5" in html
    assert "NOT_SPECIFIED_IN_SOURCE" in html
    assert "operational_use_allowed" in html
    assert "534 subdistricts (all districts)" in html
    assert "serviceability, booking, fares, dispatch or geofence activation" in html

    report_path = Path(__file__).resolve().parents[2] / "data" / "geofences" / "bihar" / "soi_subdistrict_display" / "validation_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "VALIDATED_DISPLAY_ONLY_REFERENCE"
    assert report["district_count"] == 38
    assert report["subdistrict_count"] == 534
    assert len(report["districts"]) == 38
    assert report["geometry_types_epsg4326"] == {"MultiPolygon": 55, "Polygon": 479}
    assert all(item["positive_area_overlap_pairs"] == 0 for item in report["districts"].values())
    assert all(item["union_parent_symmetric_difference_area_m2"] == 0.0 for item in report["districts"].values())
    assert all(item["all_subdistricts_within_parent"] for item in report["districts"].values())
    assert all(item["classification_inference_applied"] is False for item in report["districts"].values())
