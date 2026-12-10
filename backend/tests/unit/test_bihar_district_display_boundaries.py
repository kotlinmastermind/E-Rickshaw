"""Tests for the display-only Survey of India Bihar 38-district references."""
import base64
import gzip
import hashlib
import json
from pathlib import Path

import pytest
from shapely.geometry import shape

from backend.api.routes.location import (
    _BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ_B64,
    _promote_samastipur_simplified_ring_for_display,
    get_bihar_district_display_boundaries,
)

EXPECTED_DISTRICTS = {
    "203": "Pashchim Champaran",
    "204": "Purba Champaran",
    "205": "Sheohar",
    "206": "Sitamarhi",
    "207": "Madhubani",
    "208": "Supaul",
    "209": "Araria",
    "210": "Kishanganj",
    "211": "Purnia",
    "212": "Katihar",
    "213": "Madhepura",
    "214": "Saharsa",
    "215": "Darbhanga",
    "216": "Muzaffarpur",
    "217": "Gopalganj",
    "218": "Siwan",
    "219": "Saran",
    "220": "Vaishali",
    "221": "Samastipur",
    "222": "Begusarai",
    "223": "Khagaria",
    "224": "Bhagalpur",
    "225": "Banka",
    "226": "Munger",
    "227": "Lakhisarai",
    "228": "Sheikhpura",
    "229": "Nalanda",
    "230": "Patna",
    "231": "Bhojpur",
    "232": "Buxar",
    "233": "Kaimur (Bhabua)",
    "234": "Rohtas",
    "235": "Aurangabad",
    "236": "Gaya",
    "237": "Nawada",
    "238": "Jamui",
    "239": "Jehanabad",
    "240": "Arwal",
}


@pytest.mark.asyncio
async def test_bihar_soi_display_endpoint_returns_all_38_epsg4326_districts():
    response = await get_bihar_district_display_boundaries()

    assert response.media_type == "application/geo+json"
    assert response.headers["X-Geo-Reference-Only"] == "true"
    assert response.headers["X-Operational-Use-Allowed"] == "false"
    assert "max-age=86400" in response.headers["Cache-Control"]

    document = json.loads(response.body)
    assert document["type"] == "FeatureCollection"
    assert document["source_metadata"]["target_crs"] == "EPSG:4326"
    assert document["source_metadata"]["district_count"] == 38
    assert document["source_metadata"]["operational_use_allowed"] is False
    assert "formal publication/revision" in document["source_metadata"]["source_provenance_note"]
    assert len(document["features"]) == 38

    by_code = {
        feature["properties"]["district_lgd"]: feature
        for feature in document["features"]
    }
    assert set(by_code) == set(EXPECTED_DISTRICTS)
    assert len(by_code) == 38
    for code, expected_name in EXPECTED_DISTRICTS.items():
        feature = by_code[code]
        properties = feature["properties"]
        assert properties["district"] == expected_name
        assert properties["state_lgd"] == "10"
        assert properties["operational_use_allowed"] is False
        geometry = shape(feature["geometry"])
        assert geometry.is_valid
        min_lng, min_lat, max_lng, max_lat = geometry.bounds
        assert 80 <= min_lng <= 90
        assert 20 <= min_lat <= 30
        assert 80 <= max_lng <= 90
        assert 20 <= max_lat <= 30

    samastipur = by_code["221"]
    assert samastipur["properties"]["render_mode"] == "POLYGON"
    assert samastipur["geometry"]["type"] == "Polygon"
    assert samastipur["properties"]["geometry_status"] == (
        "INVALID_SOURCE_SIMPLIFIED_RING_VALID_FOR_DISPLAY"
    )
    assert samastipur["properties"]["source_geometry_status"] == (
        "INVALID_SELF_INTERSECTION_OUTLINE_ONLY"
    )
    assert samastipur["properties"]["display_geometry_method"] == (
        "POLYGON_FROM_CLOSED_SIMPLE_SIMPLIFIED_SOURCE_RING"
    )
    assert samastipur["properties"]["display_boundary_unchanged"] is True
    assert "Self-intersection" in samastipur["properties"]["source_validity_reason"]
    assert document["source_metadata"]["samastipur_display_promotion"]["status"] == (
        "PROMOTED_TO_POLYGON"
    )
    assert document["source_metadata"]["samastipur_display_promotion"]["boundary_unchanged"] is True

    outline_features = [
        feature for feature in document["features"]
        if feature["properties"]["render_mode"] == "OUTLINE_ONLY"
    ]
    assert outline_features == []
    polygon_features = [
        feature for feature in document["features"]
        if feature["properties"]["render_mode"] == "POLYGON"
    ]
    assert len(polygon_features) == 38
    assert all(feature["geometry"]["type"] in ("Polygon", "MultiPolygon") for feature in polygon_features)

    west, south, east, north = document["bbox"]
    assert 83 <= west < east <= 89
    assert 24 <= south < north <= 28
    assert document["source_metadata"]["cartographic_simplification_tolerance_m"] == 1000.0


@pytest.mark.asyncio
async def test_bihar_soi_display_endpoint_serves_the_committed_gzip_asset():
    assert _BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ_B64.is_file()
    asset_text = _BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ_B64.read_text(encoding="ascii")
    assert len(asset_text) == 55112
    assert hashlib.sha256(asset_text.encode("ascii")).hexdigest() == "bb6fd010890e79c30fa1dd534b2b658f57b51b03db2a715876d8c1b31c2ad116"

    compressed = base64.b64decode(asset_text.strip(), validate=True)
    assert len(compressed) == 41332
    assert hashlib.sha256(compressed).hexdigest() == "92f96a1e56acded128e84d258a21f839c86d84f1b39bc9db3b7fe0493ce000a9"
    expected_body = gzip.decompress(compressed)
    raw_document = json.loads(expected_body)
    assert len(raw_document["features"]) == 38
    raw_samastipur = next(
        feature for feature in raw_document["features"]
        if feature["properties"]["district_lgd"] == "221"
    )
    assert raw_samastipur["properties"]["render_mode"] == "OUTLINE_ONLY"
    assert raw_samastipur["geometry"]["type"] == "LineString"

    response = await get_bihar_district_display_boundaries()
    assert response.body != expected_body
    served_document = json.loads(response.body)
    served_samastipur = next(
        feature for feature in served_document["features"]
        if feature["properties"]["district_lgd"] == "221"
    )
    source_line = shape(raw_samastipur["geometry"])
    served_polygon = shape(served_samastipur["geometry"])
    assert served_polygon.geom_type == "Polygon"
    assert served_polygon.is_valid
    assert source_line.is_ring and source_line.is_simple
    assert source_line.equals(served_polygon.boundary)
    assert len(response.body) > 0


def test_non_simple_samastipur_ring_remains_outline_only():
    invalid_document = {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {
                "district_lgd": "221",
                "render_mode": "OUTLINE_ONLY",
                "geometry_status": "INVALID_SELF_INTERSECTION_OUTLINE_ONLY",
            },
            "geometry": {
                "type": "LineString",
                "coordinates": [
                    [85.0, 25.0], [86.0, 26.0], [85.0, 26.0],
                    [86.0, 25.0], [85.0, 25.0],
                ],
            },
        }],
    }
    source_payload = json.dumps(invalid_document).encode("utf-8")
    assert _promote_samastipur_simplified_ring_for_display(source_payload) == source_payload


def test_admin_map_requires_all_38_bihar_districts_and_keeps_live_camera_priority():
    html_path = Path(__file__).resolve().parents[2] / "static" / "admin" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    assert "Array.from({ length: 38 }" in html
    assert "receivedCodes.size !== expectedCodes.size" in html
    assert "STATE.mapHasFitLiveEntities" in html
    assert "/api/v1/location/bihar/district-boundaries?v=2" in html
    assert "Samastipur must be a valid display-only polygon" in html
