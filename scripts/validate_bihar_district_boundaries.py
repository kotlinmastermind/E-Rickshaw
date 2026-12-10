#!/usr/bin/env python3
"""Validate the unmodified NIC Bihar four-district GeoJSON source.

The validator never edits source geometry. It measures pairwise intersections
geodesically on WGS84 and writes a deterministic provenance/report artifact.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from itertools import combinations
from pathlib import Path
from typing import Any

from pyproj import Geod
from shapely.geometry import shape
from shapely.validation import explain_validity

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "backend/data/geofences/bihar/bihar_four_districts.geojson"
REPORT = ROOT / "backend/data/geofences/bihar/validation_report.json"
EXPECTED = {
    "VAISHALI": "220",
    "PATNA": "230",
    "SAMASTIPUR": "221",
    "SARAN": "219",
}
GEOD = Geod(ellps="WGS84")
MAX_POLYGON_VERTICES = 10_000


def _polygon_vertex_counts(geometry: Any) -> dict[str, int]:
    """Count every coordinate in a Polygon, including closed interior rings."""
    exterior_vertices = len(geometry.exterior.coords)
    interior_vertices = sum(len(ring.coords) for ring in geometry.interiors)
    return {
        "total_vertices": exterior_vertices + interior_vertices,
        "exterior_vertices": exterior_vertices,
        "interior_rings": len(geometry.interiors),
        "interior_vertices": interior_vertices,
    }


def _validate_polygon_vertex_limit(district_name: str, geometry: Any) -> dict[str, int]:
    counts = _polygon_vertex_counts(geometry)
    if counts["total_vertices"] > MAX_POLYGON_VERTICES:
        raise ValueError(
            f"{district_name} exceeds the {MAX_POLYGON_VERTICES:,}-vertex activation limit "
            "across exterior and interior rings "
            f"({counts['total_vertices']:,} total vertices)"
        )
    return counts


def _geodesic_area_km2(geometry: Any) -> float:
    area_m2, _ = GEOD.geometry_area_perimeter(geometry)
    return abs(float(area_m2)) / 1_000_000.0


def build_report() -> dict[str, Any]:
    source_bytes = SOURCE.read_bytes()
    payload = json.loads(source_bytes)
    if payload.get("type") != "FeatureCollection":
        raise ValueError("Source must be a GeoJSON FeatureCollection")

    features: dict[str, Any] = {}
    district_report: dict[str, Any] = {}
    for feature in payload.get("features", []):
        props = feature.get("properties") or {}
        name = str(props.get("DISTRICT", "")).upper()
        if name not in EXPECTED or name in features:
            raise ValueError(f"Unexpected or duplicate district feature: {name!r}")
        if str(props.get("DIST_CODE")) != EXPECTED[name]:
            raise ValueError(f"District code mismatch for {name}")
        if str(props.get("ST_CODE")) != "10":
            raise ValueError(f"{name} is not a Bihar district feature")
        geometry = shape(feature.get("geometry") or {})
        if geometry.geom_type != "Polygon":
            raise ValueError(f"{name} must be a Polygon, got {geometry.geom_type}")
        if geometry.is_empty or not geometry.is_valid:
            raise ValueError(f"{name} geometry invalid: {explain_validity(geometry)}")
        vertex_counts = _validate_polygon_vertex_limit(name, geometry)
        features[name] = geometry
        district_report[name] = {
            "district_code": EXPECTED[name],
            "vertices": vertex_counts["total_vertices"],
            "exterior_vertices": vertex_counts["exterior_vertices"],
            "interior_rings": vertex_counts["interior_rings"],
            "interior_vertices": vertex_counts["interior_vertices"],
            "source_area_km2": round(_geodesic_area_km2(geometry), 6),
            "geometry_valid": True,
        }

    if set(features) != set(EXPECTED):
        raise ValueError(f"Expected districts {sorted(EXPECTED)}, got {sorted(features)}")

    overlaps: list[dict[str, Any]] = []
    shared_boundary_pairs: list[list[str]] = []
    for left_name, right_name in combinations(sorted(features), 2):
        intersection = features[left_name].intersection(features[right_name])
        if intersection.is_empty:
            continue
        area_km2 = _geodesic_area_km2(intersection)
        if area_km2 > 0:
            centroid = intersection.centroid
            overlaps.append({
                "districts": [left_name, right_name],
                "overlap_area_km2": round(area_km2, 9),
                "overlap_area_m2": round(area_km2 * 1_000_000, 6),
                "centroid_lng_lat": [
                    round(float(centroid.x), 8),
                    round(float(centroid.y), 8),
                ],
            })
        elif intersection.geom_type in {"LineString", "MultiLineString", "Point", "MultiPoint"}:
            shared_boundary_pairs.append([left_name, right_name])

    return {
        "report_version": 3,
        "retrieved_on": "2026-12-09",
        "source": "https://gisserver.bihar.gov.in/arcgis/rest/services/AdministrativrBoundaries/District/MapServer/0",
        "portal": "https://gis.bihar.gov.in/DEPTS/HomeDepartment.aspx",
        "spatial_reference": "EPSG:4326",
        "measurement": "WGS84 ellipsoidal geodesic area (pyproj.Geod), computed from exact Shapely intersections; no clipping or simplification.",
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "status": "BLOCKED_PENDING_TOPOLOGY_REVIEW" if overlaps else "TOPOLOGY_VALID",
        "districts": district_report,
        "positive_area_overlap_pairs": overlaps,
        "shared_boundary_only_pairs": shared_boundary_pairs,
        "activation_decision": (
            "Do not seed or activate these four service areas until every positive-area "
            "overlap is resolved by an explicitly reviewed authoritative boundary correction."
            if overlaps else
            "Geometry topology checks passed; this report alone does not authorize database activation."
        ),
        "proposed_operating_city_mapping": {
            "VAISHALI": "HAJIPUR",
            "PATNA": "PATNA",
            "SAMASTIPUR": "SAMASTIPUR",
            "SARAN": "CHAPRA",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write-report", action="store_true", help="write deterministic validation_report.json")
    mode.add_argument("--check", action="store_true", help="fail if committed report is stale")
    args = parser.parse_args()

    try:
        report = build_report()
    except Exception as exc:
        print(f"GIS validation failed: {exc}", file=sys.stderr)
        return 1

    rendered = json.dumps(report, indent=2, sort_keys=False) + "\n"
    if args.write_report:
        REPORT.write_text(rendered, encoding="utf-8")
        print(f"Wrote {REPORT.relative_to(ROOT)}")
    else:
        committed = REPORT.read_text(encoding="utf-8")
        if committed != rendered:
            print("Committed GIS validation report is stale. Run:", file=sys.stderr)
            print("python scripts/validate_bihar_district_boundaries.py --write-report", file=sys.stderr)
            return 1
        print("Bihar district boundary source and committed validation report: PASS")
    print(f"Districts: {len(report['districts'])}; positive-area overlaps: {len(report['positive_area_overlap_pairs'])}")
    for overlap in report["positive_area_overlap_pairs"]:
        print(
            f"BLOCKER {overlap['districts'][0]} / {overlap['districts'][1]}: "
            f"{overlap['overlap_area_m2']:.6f} m²"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

