"""Tests for display-only Survey of India Bihar boundary references."""
import base64
import gzip
import hashlib
import json

import pytest
from shapely.geometry import shape

from backend.api.routes.location import (
    _BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ_B64,
    get_bihar_district_display_boundaries,
)


@pytest.mark.asyncio
async def test_bihar_soi_display_endpoint_returns_epsg4326_reference_only():
    response = await get_bihar_district_display_boundaries()

    assert response.media_type == "application/geo+json"
    assert response.headers["X-Geo-Reference-Only"] == "true"
    assert response.headers["X-Operational-Use-Allowed"] == "false"
    assert "max-age=86400" in response.headers["Cache-Control"]

    document = json.loads(response.body)
    assert document["type"] == "FeatureCollection"
    assert document["source_metadata"]["target_crs"] == "EPSG:4326"
    assert document["source_metadata"]["operational_use_allowed"] is False
    assert len(document["features"]) == 4

    by_code = {
        feature["properties"]["district_lgd"]: feature
        for feature in document["features"]
    }
    assert set(by_code) == {"219", "220", "221", "230"}
    assert by_code["219"]["properties"]["district"] == "Saran"
    assert by_code["220"]["properties"]["district"] == "Vaishali"
    assert by_code["230"]["properties"]["district"] == "Patna"

    expected_modes = {
        "219": ("POLYGON", "Polygon"),
        "220": ("POLYGON", "Polygon"),
        "221": ("OUTLINE_ONLY", "LineString"),
        "230": ("POLYGON", "MultiPolygon"),
    }
    for code, (render_mode, geometry_type) in expected_modes.items():
        feature = by_code[code]
        assert feature["properties"]["render_mode"] == render_mode
        assert feature["properties"]["operational_use_allowed"] is False
        geometry = shape(feature["geometry"])
        assert geometry.geom_type == geometry_type
        assert geometry.is_valid
        min_lng, min_lat, max_lng, max_lat = geometry.bounds
        assert 80 <= min_lng <= 90
        assert 20 <= min_lat <= 30
        assert 80 <= max_lng <= 90
        assert 20 <= max_lat <= 30

    samastipur = by_code["221"]
    assert samastipur["properties"]["geometry_status"] == (
        "INVALID_SELF_INTERSECTION_OUTLINE_ONLY"
    )
    assert "Self-intersection" in samastipur["properties"]["source_validity_reason"]


@pytest.mark.asyncio
async def test_bihar_soi_display_endpoint_serves_the_committed_gzip_asset():
    assert _BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ_B64.is_file()
    asset_text = _BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ_B64.read_text(encoding="ascii")
    assert len(asset_text) == 14852
    assert hashlib.sha256(asset_text.encode("ascii")).hexdigest() == (
        "1287c1e8a8b6ef422f96fc80911a6ea2ea0297ec53321dbd0c30036f8cc9955b"
    )
    compressed = base64.b64decode(asset_text.strip(), validate=True)
    assert len(compressed) == 11139
    assert hashlib.sha256(compressed).hexdigest() == (
        "a8b09568177123169289012f7b65826b014ba06357f549d50f0bbf25ee39d2da"
    )
    expected_body = gzip.decompress(compressed)
    response = await get_bihar_district_display_boundaries()
    assert response.body == expected_body
    assert len(expected_body) > 0
