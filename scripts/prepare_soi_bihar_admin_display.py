#!/usr/bin/env python3
"""Generate the display-only Survey of India Bihar district GeoJSON asset.

Reads the source projection from BIHAR_DISTRICT_BDY.prj and never repairs source
polygons. Invalid Samastipur is exported as outline-only linework.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import shapefile
from pyproj import CRS, Transformer
from shapely.geometry import LineString, MultiLineString, mapping, shape
from shapely.ops import transform as transform_geometry
from shapely.validation import explain_validity

DISTRICTS = {"219": "SARAN", "220": "VAISHALI", "221": "SAMASTIPUR", "230": "PATNA"}
ARCHIVE_SHA256 = "99503bdcc394bf19a123ab5d6d423a1d6411c8a7b6fc47496aa954eb4703c5d9"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_rings_as_lines(geometry):
    polygons = list(geometry.geoms) if geometry.geom_type == "MultiPolygon" else [geometry]
    lines = []
    for polygon in polygons:
        lines.append(LineString(polygon.exterior.coords))
        lines.extend(LineString(ring.coords) for ring in polygon.interiors)
    return lines[0] if len(lines) == 1 else MultiLineString(lines)


def generate(archive_path: Path, output_path: Path, tolerance_m: float) -> dict:
    if not 0 < tolerance_m <= 500:
        raise ValueError("Display simplification tolerance must be in (0, 500] metres")
    if file_sha256(archive_path) != ARCHIVE_SHA256:
        raise ValueError("Source archive SHA-256 mismatch; inspect the archive before regeneration")

    with tempfile.TemporaryDirectory(prefix="soi_bihar_display_") as temp:
        root = Path(temp)
        with zipfile.ZipFile(archive_path) as archive:
            for item in archive.infolist():
                path = PurePosixPath(item.filename)
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError(f"Unsafe ZIP member: {item.filename}")
            archive.extractall(root)

        candidates = list(root.rglob("BIHAR_DISTRICT_BDY.shp"))
        if len(candidates) != 1:
            raise FileNotFoundError(f"Expected one district Shapefile, found {len(candidates)}")
        shp_path = candidates[0]
        source_crs = CRS.from_wkt(shp_path.with_suffix(".prj").read_text(encoding="utf-8-sig"))
        transformer = Transformer.from_crs(source_crs, CRS.from_epsg(4326), always_xy=True)
        features, found = [], set()
        invalid_sources = []
        reader = shapefile.Reader(str(shp_path), encoding="utf-8")
        for item in reader.iterShapeRecords():
            attrs = item.record.as_dict()
            code = str(attrs.get("DIST_LGD", "")).strip()
            if code not in DISTRICTS:
                continue
            if code in found or str(attrs.get("STATE_LGD", "")).strip() != "10":
                raise ValueError(f"Duplicate district or non-Bihar LGD identity: {code}")
            found.add(code)
            source_geom = shape(item.shape.__geo_interface__)
            valid = bool(source_geom.is_valid)
            reason = None
            if not valid:
                reason = explain_validity(source_geom)
                invalid_sources.append({
                    "district": DISTRICTS[code].title(),
                    "district_lgd": code,
                    "source_validity_reason": reason,
                })
                if code != "221":
                    raise ValueError(f"Unexpected invalid source polygon {code}: {reason}")
            display_geom = source_geom if valid else source_rings_as_lines(source_geom)
            display_geom = display_geom.simplify(tolerance_m, preserve_topology=True)
            if display_geom.is_empty or not display_geom.is_valid:
                raise ValueError(f"Display geometry is invalid for district {code}")
            target_geom = transform_geometry(transformer.transform, display_geom)
            min_x, min_y, max_x, max_y = target_geom.bounds
            if not (80 <= min_x <= max_x <= 90 and 20 <= min_y <= max_y <= 30):
                raise ValueError(f"Converted coordinates outside Bihar bounds for district {code}")
            features.append({
                "type": "Feature",
                "id": int(code),
                "properties": {
                    "district": DISTRICTS[code],
                    "district_lgd": code,
                    "state_lgd": "10",
                    "geometry_status": "VALID" if valid else "INVALID_SELF_INTERSECTION_OUTLINE_ONLY",
                    "render_mode": "POLYGON" if valid else "OUTLINE_ONLY",
                    "operational_use_allowed": False,
                    "source_validity_reason": reason,
                },
                "geometry": mapping(target_geom),
            })

    if found != set(DISTRICTS):
        raise ValueError(f"Requested LGD codes missing: {sorted(set(DISTRICTS) - found)}")
    features.sort(key=lambda feature: feature["properties"]["district_lgd"])
    document = {
        "type": "FeatureCollection",
        "name": "Survey of India Bihar district references - admin map display only",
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
            "cartographic_simplification_tolerance_m": tolerance_m,
            "operational_use_allowed": False,
            "note": "Display reference only. Never use this dataset for serviceability, fare selection, dispatch, geofence activation or legal jurisdiction decisions. Invalid Samastipur source polygon is provided as outline-only linework; no geometry repair was applied.",
        },
        "features": features,
    }
    raw = (json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    compressed = gzip.compress(raw, mtime=0)
    output_path.write_bytes(compressed)
    runtime_asset_path = output_path.with_name(output_path.name + ".b64")
    import base64
    runtime_asset_path.write_text(base64.b64encode(compressed).decode("ascii"), encoding="ascii")
    return {
        "report_version": 1,
        "status": "DISPLAY_ONLY_WITH_SAMASTIPUR_OUTLINE_WARNING",
        "source_archive": archive_path.name,
        "source_archive_sha256": ARCHIVE_SHA256,
        "source_crs": source_crs.name,
        "target_crs": "EPSG:4326",
        "district_codes": sorted(found),
        "feature_count": len(features),
        "invalid_source_geometries": invalid_sources,
        "render_modes": {
            "polygons": sum(1 for feature in features if feature["properties"]["render_mode"] == "POLYGON"),
            "outline_only": sum(1 for feature in features if feature["properties"]["render_mode"] == "OUTLINE_ONLY"),
        },
        "cartographic_simplification_tolerance_m": tolerance_m,
        "operational_use_allowed": False,
        "output_file": output_path.name,
        "output_bytes": len(compressed),
        "output_sha256": file_sha256(output_path),
        "runtime_asset_file": runtime_asset_path.name,
        "runtime_asset_bytes": runtime_asset_path.stat().st_size,
        "runtime_asset_sha256": file_sha256(runtime_asset_path),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-zip", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--tolerance-m", type=float, default=500.0)
    parser.add_argument("--write-report", type=Path, required=True)
    args = parser.parse_args()
    report = generate(args.input_zip.resolve(), args.output.resolve(), args.tolerance_m)
    args.write_report.parent.mkdir(parents=True, exist_ok=True)
    args.write_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
