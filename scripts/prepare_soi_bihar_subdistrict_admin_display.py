#!/usr/bin/env python3
"""Build a read-only, display-only GeoJSON reference for all 534 Bihar subdistricts.

Input shapefiles are extracted from the pinned Survey of India ABDB archive.
No geometry repair, clipping, snapping, or simplification is performed.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import shapefile
from pyproj import CRS, Transformer
from shapely import transform as transform_geometry
from shapely.geometry import shape, mapping
from shapely.ops import unary_union

SOURCE_ARCHIVE_SHA256 = "1712d555e8dfcc6fc976deaecf3754a41b46171d14a2fba1368e197110ee9bf3"
SOURCE_ARCHIVE_NAME = "State_District_Subdistrict_PAN INDIA.rar"
# Exact Bihar district LGD identities and contiguous SUBDIS_LGD ranges in
# the checksum-pinned Survey of India ABDB source.
_TARGET_DISTRICT_RANGES = {
    "203": ("Pashchim Champaran", 1013, 1030),
    "204": ("Purba Champaran", 1031, 1057),
    "205": ("Sheohar", 1058, 1062),
    "206": ("Sitamarhi", 1063, 1079),
    "207": ("Madhubani", 1080, 1100),
    "208": ("Supaul", 1101, 1111),
    "209": ("Araria", 1112, 1120),
    "210": ("Kishanganj", 1121, 1127),
    "211": ("Purnia", 1128, 1141),
    "212": ("Katihar", 1142, 1157),
    "213": ("Madhepura", 1158, 1170),
    "214": ("Saharsa", 1171, 1180),
    "215": ("Darbhanga", 1181, 1198),
    "216": ("Muzaffarpur", 1199, 1214),
    "217": ("Gopalganj", 1215, 1228),
    "218": ("Siwan", 1229, 1247),
    "219": ("Saran", 1248, 1267),
    "220": ("Vaishali", 1268, 1283),
    "221": ("Samastipur", 1284, 1303),
    "222": ("Begusarai", 1304, 1321),
    "223": ("Khagaria", 1322, 1328),
    "224": ("Bhagalpur", 1329, 1344),
    "225": ("Banka", 1345, 1355),
    "226": ("Munger", 1356, 1364),
    "227": ("Lakhisarai", 1365, 1371),
    "228": ("Sheikhpura", 1372, 1377),
    "229": ("Nalanda", 1378, 1397),
    "230": ("Patna", 1398, 1420),
    "231": ("Bhojpur", 1421, 1434),
    "232": ("Buxar", 1435, 1445),
    "233": ("Kaimur (Bhabua)", 1446, 1456),
    "234": ("Rohtas", 1457, 1475),
    "235": ("Aurangabad", 1476, 1486),
    "236": ("Gaya", 1487, 1510),
    "237": ("Nawada", 1511, 1524),
    "238": ("Jamui", 1525, 1534),
    "239": ("Jehanabad", 1535, 1541),
    "240": ("Arwal", 1542, 1546),
}
TARGET_DISTRICTS = {
    code: {"name": name, "codes": {f"{n:05d}" for n in range(first, last + 1)}}
    for code, (name, first, last) in _TARGET_DISTRICT_RANGES.items()
}
EXPECTED_CODES = set().union(*(item["codes"] for item in TARGET_DISTRICTS.values()))
EXPECTED_COUNTS = {code: len(item["codes"]) for code, item in TARGET_DISTRICTS.items()}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_layer(shp_path: Path) -> tuple[CRS, list[tuple[dict[str, Any], Any]]]:
    if not shp_path.is_file():
        raise FileNotFoundError(f"Missing source Shapefile: {shp_path}")
    prj_path = shp_path.with_suffix(".prj")
    if not prj_path.is_file():
        raise FileNotFoundError(f"Missing source projection: {prj_path}")
    crs = CRS.from_wkt(prj_path.read_text(encoding="utf-8-sig"))
    reader = shapefile.Reader(str(shp_path), encoding="utf-8")
    rows = []
    for item in reader.iterShapeRecords():
        rows.append((item.record.as_dict(), shape(item.shape.__geo_interface__)))
    return crs, rows


def generate(input_dir: Path, archive_path: Path, output_path: Path, report_path: Path) -> dict[str, Any]:
    if sha256(archive_path) != SOURCE_ARCHIVE_SHA256:
        raise ValueError("Source archive SHA-256 mismatch; inspect provenance before regenerating.")

    input_dir = input_dir.resolve()
    source_crs, subdistrict_rows = read_layer(input_dir / "Subdistrict_Boundary.shp")
    district_crs, district_rows = read_layer(input_dir / "District_Boundary.shp")
    if source_crs != district_crs:
        raise ValueError("District and subdistrict source layers have different CRSs.")

    target_parent_rows: dict[str, list[Any]] = {code: [] for code in TARGET_DISTRICTS}
    bihar_parent_codes: set[str] = set()
    for attrs, geometry in district_rows:
        if str(attrs.get("STATE_LGD", "")).strip() == "10":
            code = str(attrs.get("DIST_LGD", "")).strip()
            bihar_parent_codes.add(code)
            if code not in target_parent_rows:
                raise ValueError(f"Unexpected Bihar parent district LGD code: {code!r}")
            target_parent_rows[code].append(geometry)
    if bihar_parent_codes != set(TARGET_DISTRICTS):
        raise ValueError(
            f"Bihar parent district identity mismatch: missing={sorted(set(TARGET_DISTRICTS)-bihar_parent_codes)}, "
            f"unexpected={sorted(bihar_parent_codes-set(TARGET_DISTRICTS))}"
        )
    parents: dict[str, Any] = {}
    for code, geometries in target_parent_rows.items():
        if len(geometries) != 1:
            raise ValueError(f"Expected exactly one Bihar district parent for {code}; found {len(geometries)}.")
        parent = geometries[0]
        if parent.geom_type not in ("Polygon", "MultiPolygon") or not parent.is_valid:
            raise ValueError(f"Invalid parent district geometry for {code}.")
        parents[code] = parent

    selected: list[tuple[dict[str, Any], Any, str, str]] = []
    seen_codes: set[str] = set()
    for attrs, geometry in subdistrict_rows:
        if str(attrs.get("STATE_LGD", "")).strip() != "10":
            continue
        district_code = str(attrs.get("DIST_LGD", "")).strip()
        if district_code not in TARGET_DISTRICTS:
            raise ValueError(f"Unexpected Bihar subdistrict parent district LGD code: {district_code!r}")
        raw_code = str(attrs.get("SUBDIS_LGD", "")).strip()
        code = raw_code.zfill(5) if raw_code.isdigit() else raw_code
        if len(code) != 5 or not code.isdigit() or code in seen_codes:
            raise ValueError(f"Missing or duplicate target subdistrict LGD code: {code!r}")
        seen_codes.add(code)
        district_name = str(attrs.get("DISTRICT", "")).strip()
        subdistrict_name = str(attrs.get("SUB_DIST", "")).strip()
        if not district_name or not subdistrict_name:
            raise ValueError(f"Missing district/subdistrict name for LGD {code}.")
        if geometry.geom_type not in ("Polygon", "MultiPolygon") or geometry.is_empty or not geometry.is_valid:
            raise ValueError(f"Invalid source geometry for subdistrict LGD {code}.")
        selected.append((attrs, geometry, district_code, code))

    if seen_codes != EXPECTED_CODES:
        raise ValueError(
            f"Target subdistrict code mismatch. Missing={sorted(EXPECTED_CODES-seen_codes)}, "
            f"unexpected={sorted(seen_codes-EXPECTED_CODES)}"
        )

    transformer = Transformer.from_crs(source_crs, CRS.from_epsg(4326), always_xy=True)

    district_stats: dict[str, dict[str, Any]] = {}
    features: list[dict[str, Any]] = []
    overall_bounds = [float("inf"), float("inf"), float("-inf"), float("-inf")]
    geometry_types: dict[str, int] = {}
    for district_code, target in TARGET_DISTRICTS.items():
        rows = [(attrs, geom, code) for attrs, geom, dc, code in selected if dc == district_code]
        if len(rows) != EXPECTED_COUNTS[district_code]:
            raise ValueError(f"{target['name']} expected {EXPECTED_COUNTS[district_code]} subdistricts; found {len(rows)}.")
        parent = parents[district_code]
        geometries = [geom for _, geom, _ in rows]
        for _, geom, code in rows:
            if not parent.covers(geom):
                raise ValueError(f"Subdistrict {code} lies outside its parent district.")
        union = unary_union(geometries)
        union_difference_area_m2 = float(union.symmetric_difference(parent).area)
        if union_difference_area_m2 > 1e-6:
            raise ValueError(f"{target['name']} subdistricts do not exactly cover the parent; difference={union_difference_area_m2} m².")

        positive_overlaps = 0
        for index, geometry in enumerate(geometries):
            for other in geometries[index + 1:]:
                if geometry.intersection(other).area > 1e-6:
                    positive_overlaps += 1
        if positive_overlaps:
            raise ValueError(f"{target['name']} has {positive_overlaps} positive-area subdistrict overlaps.")

        source_type_values = sorted({
            str(attrs.get("SUBDIS_TYP") or "").strip()
            for attrs, _, _ in rows
            if str(attrs.get("SUBDIS_TYP") or "").strip()
        })
        if source_type_values:
            raise ValueError(
                f"Unexpected source SUBDIS_TYP values for {target['name']}: {source_type_values}. "
                "Review source classification before publishing."
            )
        for attrs, source_geometry, code in rows:
            target_geometry = transform_geometry(source_geometry, transformer.transform, interleaved=False)
            if target_geometry.is_empty or not target_geometry.is_valid:
                raise ValueError(f"Reprojected geometry is invalid for subdistrict {code}.")
            west, south, east, north = target_geometry.bounds
            if not (80 <= west <= east <= 90 and 20 <= south <= north <= 30):
                raise ValueError(f"Reprojected geometry is outside Bihar bounds for {code}.")
            overall_bounds = [
                min(overall_bounds[0], west), min(overall_bounds[1], south),
                max(overall_bounds[2], east), max(overall_bounds[3], north),
            ]
            geometry_types[target_geometry.geom_type] = geometry_types.get(target_geometry.geom_type, 0) + 1
            raw_type = str(attrs.get("SUBDIS_TYP") or "").strip() or None
            features.append({
                "type": "Feature",
                "id": code,
                "properties": {
                    "subdistrict": str(attrs["SUB_DIST"]).strip().title(),
                    "subdistrict_lgd": code,
                    "subdistrict_type": raw_type,
                    "subdistrict_type_status": "SOURCE_VALUE" if raw_type else "NOT_SPECIFIED_IN_SOURCE",
                    "district": target["name"],
                    "district_lgd": district_code,
                    "state": "Bihar",
                    "state_lgd": "10",
                    "operational_use_allowed": False,
                },
                "geometry": mapping(target_geometry),
            })
        geometry_counts = {}
        for geometry in geometries:
            geometry_counts[geometry.geom_type] = geometry_counts.get(geometry.geom_type, 0) + 1
        district_stats[district_code] = {
            "district": target["name"],
            "district_lgd": district_code,
            "subdistrict_count": len(rows),
            "source_geometry_types": dict(sorted(geometry_counts.items())),
            "all_source_geometries_valid": True,
            "all_subdistricts_within_parent": True,
            "positive_area_overlap_pairs": positive_overlaps,
            "union_parent_symmetric_difference_area_m2": union_difference_area_m2,
            "source_subdistrict_type_values": source_type_values,
            "classification_inference_applied": False,
        }

    features.sort(key=lambda f: (f["properties"]["district_lgd"], f["properties"]["subdistrict_lgd"]))
    document = {
        "type": "FeatureCollection",
        "name": "Survey of India all-Bihar 534 subdistrict references - admin map display only",
        "bbox": overall_bounds,
        "source_metadata": {
            "authority": "Survey of India",
            "source_archive_name": SOURCE_ARCHIVE_NAME,
            "source_archive_sha256": SOURCE_ARCHIVE_SHA256,
            "source_archive_bytes": 202548037,
            "source_archive_download_url": "https://surveyofindia.gov.in/documents/State_District_Subdistrict_PAN%20INDIA.rar",
            "source_archive_official_last_modified_utc": "2026-11-30T08:03:16Z",
            "source_archive_checksum_verification": "Official portal download SHA-256 matches the user-provided archive.",
            "source_workspace": "ABDB_CORR_2025 / UPDATED_STATE_DISTRICT_SUBDIST_2025_WITH_LGD",
            "source_layer": "Subdistrict_Boundary",
            "source_layer_total_record_count": 6668,
            "parent_source_layer": "District_Boundary",
            "source_crs_name": source_crs.name,
            "target_crs": "EPSG:4326",
            "coordinate_order": "longitude, latitude",
            "state_lgd": "10",
            "district_count": len(TARGET_DISTRICTS),
            "subdistrict_count": len(features),
            "subdistrict_counts_by_district_lgd": {
                code: EXPECTED_COUNTS[code] for code in TARGET_DISTRICTS
            },
            "district_names_by_lgd": {
                code: TARGET_DISTRICTS[code]["name"] for code in TARGET_DISTRICTS
            },
            "target_district_lgd_codes": sorted(TARGET_DISTRICTS),
            "geometry_processing": "Reprojection only; no simplification, clipping, snapping, or geometry repair.",
            "source_scale": "1:1,000,000",
            "operational_use_allowed": False,
            "subdistrict_type_note": (
                "SUBDIS_TYP is blank for all 534 Bihar records. The layer does not "
                "infer or relabel these units as Blocks, Taluks, or another administrative type."
            ),
            "provenance_limitations": (
                "The official archive filename, size and Last-Modified timestamp match the "
                "user-provided archive, and the complete official download SHA-256 matches it. "
                "The 1:1,000,000 ABDB product is a planning/cartographic reference, not "
                "street-level, cadastral, survey-grade, or legal-jurisdiction evidence."
            ),
            "note": (
                "Display reference only. Never use for serviceability, fare selection, dispatch, "
                "driver assignment, booking eligibility, geofence creation/approval/activation, "
                "or legal jurisdiction. Operational service areas remain database-owned and "
                "approval-gated."
            ),
        },
        "features": features,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    compressed = gzip.compress(raw, mtime=0)
    output_path.write_bytes(compressed)
    runtime_asset = output_path.with_name(output_path.name + ".b64")
    encoded_asset = base64.b64encode(compressed).decode("ascii")
    runtime_asset_parts = []
    part_size = 1_000_000
    for index, offset in enumerate(range(0, len(encoded_asset), part_size), start=1):
        part_path = output_path.with_name(f"{output_path.name}.b64.part-{index:02d}")
        part_content = encoded_asset[offset:offset + part_size]
        part_path.write_text(part_content, encoding="ascii")
        runtime_asset_parts.append({
            "file": part_path.name,
            "bytes": part_path.stat().st_size,
            "sha256": sha256(part_path),
        })
    runtime_asset.unlink(missing_ok=True)
    for stale_part in output_path.parent.glob(output_path.name + ".b64.part-*"):
        try:
            part_number = int(stale_part.name.rsplit("-", 1)[1])
        except (ValueError, IndexError):
            continue
        if part_number > len(runtime_asset_parts):
            stale_part.unlink(missing_ok=True)

    report = {
        "report_version": 1,
        "status": "VALIDATED_DISPLAY_ONLY_REFERENCE",
        "source_archive": SOURCE_ARCHIVE_NAME,
        "source_archive_sha256": SOURCE_ARCHIVE_SHA256,
        "source_layer": "Subdistrict_Boundary",
        "parent_source_layer": "District_Boundary",
        "source_crs": source_crs.name,
        "target_crs": "EPSG:4326",
        "district_count": len(TARGET_DISTRICTS),
        "subdistrict_count": len(features),
        "subdistrict_codes": sorted(seen_codes),
        "districts": district_stats,
        "geometry_types_epsg4326": dict(sorted(geometry_types.items())),
        "bbox_lon_lat": overall_bounds,
        "geometry_processing": "No simplification, clipping, snapping, or repair.",
        "operational_use_allowed": False,
        "geojson_gzip_file": output_path.name,
        "geojson_gzip_bytes": len(compressed),
        "geojson_gzip_sha256": sha256(output_path),
        "runtime_asset_encoding": "base64 concatenated in numeric part order",
        "runtime_asset_files": runtime_asset_parts,
        "runtime_asset_bytes": len(encoded_asset),
        "runtime_asset_sha256": hashlib.sha256(encoded_asset.encode("ascii")).hexdigest(),
        "uncompressed_geojson_bytes": len(raw),
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path, help="Directory containing extracted District_Boundary and Subdistrict_Boundary shapefiles.")
    parser.add_argument("--source-archive", required=True, type=Path, help="Pinned Survey of India RAR archive; used for SHA-256 provenance verification.")
    parser.add_argument("--output", required=True, type=Path, help="Gzip GeoJSON output path.")
    parser.add_argument("--write-report", required=True, type=Path, help="Validation report output path.")
    args = parser.parse_args()
    print(json.dumps(generate(args.input_dir, args.source_archive, args.output, args.write_report), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
