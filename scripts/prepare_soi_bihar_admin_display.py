#!/usr/bin/env python3
"""Generate all 38 Bihar district boundaries as a display-only GeoJSON asset.

The source projection is read from BIHAR_DISTRICT_BDY.prj. The script only
transforms and cartographically simplifies valid source polygons. The invalid
Samastipur polygon is preserved as outline-only linework; it is never repaired.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import shapefile
from pyproj import CRS, Transformer
from shapely.geometry import LineString, MultiLineString, mapping, shape
from shapely.ops import transform as transform_geometry
from shapely.validation import explain_validity

EXPECTED_DISTRICT_CODES = {str(code) for code in range(203, 241)}
EXPECTED_INVALID_DISTRICT_CODES = {"221"}
ARCHIVE_SHA256 = "99503bdcc394bf19a123ab5d6d423a1d6411c8a7b6fc47496aa954eb4703c5d9"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_rings_as_lines(geometry):
    """Preserve every exterior/interior source ring without filling or repair."""
    polygons = list(geometry.geoms) if geometry.geom_type == "MultiPolygon" else [geometry]
    lines = []
    for polygon in polygons:
        lines.append(LineString(polygon.exterior.coords))
        lines.extend(LineString(ring.coords) for ring in polygon.interiors)
    return lines[0] if len(lines) == 1 else MultiLineString(lines)


def generate(archive_path: Path, output_path: Path, tolerance_m: float) -> dict[str, Any]:
    if not 0 < tolerance_m <= 1000:
        raise ValueError("Display simplification tolerance must be in (0, 1000] metres")
    if file_sha256(archive_path) != ARCHIVE_SHA256:
        raise ValueError("Source archive SHA-256 mismatch; inspect the archive before regeneration")

    with tempfile.TemporaryDirectory(prefix="soi_bihar_display_") as temp:
        root = Path(temp)
        with zipfile.ZipFile(archive_path) as archive:
            for item in archive.infolist():
                member = PurePosixPath(item.filename)
                if member.is_absolute() or ".." in member.parts:
                    raise ValueError(f"Unsafe ZIP member: {item.filename}")
            archive.extractall(root)

        candidates = list(root.rglob("BIHAR_DISTRICT_BDY.shp"))
        if len(candidates) != 1:
            raise FileNotFoundError(f"Expected one district Shapefile, found {len(candidates)}")
        shp_path = candidates[0]
        source_crs = CRS.from_wkt(shp_path.with_suffix(".prj").read_text(encoding="utf-8-sig"))
        transformer = Transformer.from_crs(source_crs, CRS.from_epsg(4326), always_xy=True)
        reader = shapefile.Reader(str(shp_path), encoding="utf-8")
        features: list[dict[str, Any]] = []
        found: set[str] = set()
        invalid_sources: list[dict[str, Any]] = []
        geometry_types: dict[str, int] = {}
        bounds = [float("inf"), float("inf"), float("-inf"), float("-inf")]

        for item in reader.iterShapeRecords():
            attrs = item.record.as_dict()
            code = str(attrs.get("DIST_LGD", "")).strip()
            state_code = str(attrs.get("STATE_LGD", "")).strip()
            if state_code != "10":
                raise ValueError(f"Non-Bihar feature found in Bihar district layer: LGD {code}")
            if code not in EXPECTED_DISTRICT_CODES:
                raise ValueError(f"Unexpected Bihar district LGD code: {code}")
            if code in found:
                raise ValueError(f"Duplicate Bihar district LGD code: {code}")

            district_name = str(attrs.get("DISTRICT", "")).strip()
            if not district_name:
                raise ValueError(f"Missing district name for LGD code {code}")
            found.add(code)

            source_geom = shape(item.shape.__geo_interface__)
            valid = bool(source_geom.is_valid)
            reason = None
            if not valid:
                reason = explain_validity(source_geom)
                invalid_sources.append({
                    "district": district_name.title(),
                    "district_lgd": code,
                    "source_validity_reason": reason,
                })
                if code not in EXPECTED_INVALID_DISTRICT_CODES:
                    raise ValueError(f"Unexpected invalid source polygon {code}: {reason}")
                display_geom = source_rings_as_lines(source_geom)
            else:
                display_geom = source_geom

            display_geom = display_geom.simplify(tolerance_m, preserve_topology=True)
            if display_geom.is_empty or not display_geom.is_valid:
                raise ValueError(f"Display geometry is invalid for district {code}")

            target_geom = transform_geometry(transformer.transform, display_geom)
            if target_geom.is_empty or not target_geom.is_valid:
                raise ValueError(f"Converted display geometry is invalid for district {code}")
            min_x, min_y, max_x, max_y = target_geom.bounds
            if not (80 <= min_x <= max_x <= 90 and 20 <= min_y <= max_y <= 30):
                raise ValueError(f"Converted coordinates outside Bihar bounds for district {code}")
            bounds = [
                min(bounds[0], min_x), min(bounds[1], min_y),
                max(bounds[2], max_x), max(bounds[3], max_y),
            ]
            geometry_types[target_geom.geom_type] = geometry_types.get(target_geom.geom_type, 0) + 1

            features.append({
                "type": "Feature",
                "id": int(code),
                "properties": {
                    "district": district_name.title(),
                    "district_lgd": code,
                    "state_lgd": "10",
                    "geometry_status": "VALID" if valid else "INVALID_SELF_INTERSECTION_OUTLINE_ONLY",
                    "render_mode": "POLYGON" if valid else "OUTLINE_ONLY",
                    "operational_use_allowed": False,
                    "source_validity_reason": reason,
                },
                "geometry": mapping(target_geom),
            })

    if found != EXPECTED_DISTRICT_CODES:
        missing = sorted(EXPECTED_DISTRICT_CODES - found)
        raise ValueError(f"Expected all 38 Bihar districts; missing LGD codes: {missing}")
    invalid_codes = {item["district_lgd"] for item in invalid_sources}
    if invalid_codes != EXPECTED_INVALID_DISTRICT_CODES:
        raise ValueError(
            "Source geometry validity changed; expected only Samastipur (221) "
            f"to be invalid, found {sorted(invalid_codes)}"
        )

    features.sort(key=lambda feature: feature["properties"]["district_lgd"])
    district_names = [feature["properties"]["district"] for feature in features]
    if len(set(district_names)) != 38:
        raise ValueError("Bihar district names are not unique")

    document = {
        "type": "FeatureCollection",
        "name": "Survey of India Bihar district references - all 38 districts - admin map display only",
        "bbox": bounds,
        "source_metadata": {
            "authority": "Survey of India",
            "source_archive_sha256": ARCHIVE_SHA256,
            "source_crs_name": source_crs.name,
            "source_crs_authority": source_crs.to_authority(),
            "target_crs": "EPSG:4326",
            "coordinate_order": "longitude, latitude",
            "source_layer": "BIHAR_DISTRICT_BDY",
            "source_metadata_workspace": "ABDB_CORR_2025 / UPDATED_STATE_DISTRICT_SUBDIST_2025_WITH_LGD",
            "source_sync_date": "2025-10-16",
            "source_metadata_created": "2025-12-12",
            "district_count": 38,
            "cartographic_simplification_tolerance_m": tolerance_m,
            "operational_use_allowed": False,
            "source_provenance_note": (
                "The supplied archive metadata identifies Survey of India and the "
                "ABDB_CORR_2025 workspace; the formal publication/revision and "
                "positional-accuracy specification were not independently established."
            ),
            "note": (
                "Display reference only. Never use this dataset for serviceability, fare "
                "selection, dispatch, geofence activation or legal jurisdiction decisions. "
                "The invalid Samastipur source polygon is provided as outline-only linework; "
                "no geometry repair was applied."
            ),
        },
        "features": features,
    }
    raw = (
        json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    compressed = gzip.compress(raw, mtime=0)
    output_path.write_bytes(compressed)
    runtime_asset_path = output_path.with_name(output_path.name + ".b64")
    runtime_asset_path.write_text(base64.b64encode(compressed).decode("ascii"), encoding="ascii")

    return {
        "report_version": 2,
        "status": "DISPLAY_ONLY_WITH_SAMASTIPUR_OUTLINE_WARNING",
        "source_archive": archive_path.name,
        "source_archive_sha256": ARCHIVE_SHA256,
        "source_layer": "BIHAR_DISTRICT_BDY",
        "source_crs": source_crs.name,
        "target_crs": "EPSG:4326",
        "district_count": len(features),
        "district_codes": [feature["properties"]["district_lgd"] for feature in features],
        "district_names": district_names,
        "geometry_types": geometry_types,
        "invalid_source_geometries": invalid_sources,
        "render_modes": {
            "polygons": sum(
                1 for feature in features if feature["properties"]["render_mode"] == "POLYGON"
            ),
            "outline_only": sum(
                1 for feature in features if feature["properties"]["render_mode"] == "OUTLINE_ONLY"
            ),
        },
        "bounds_lon_lat": bounds,
        "cartographic_simplification_tolerance_m": tolerance_m,
        "operational_use_allowed": False,
        "output_file": output_path.name,
        "output_bytes": len(compressed),
        "output_sha256": file_sha256(output_path),
        "runtime_asset_file": runtime_asset_path.name,
        "runtime_asset_bytes": runtime_asset_path.stat().st_size,
        "runtime_asset_sha256": file_sha256(runtime_asset_path),
        "uncompressed_geojson_bytes": len(raw),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-zip", required=True, type=Path, help="Survey of India source ZIP")
    parser.add_argument("--output", required=True, type=Path, help="Compressed GeoJSON output path")
    parser.add_argument("--tolerance-m", type=float, default=1000.0)
    parser.add_argument("--write-report", type=Path, required=True)
    args = parser.parse_args()

    report = generate(args.input_zip.resolve(), args.output.resolve(), args.tolerance_m)
    args.write_report.parent.mkdir(parents=True, exist_ok=True)
    args.write_report.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
