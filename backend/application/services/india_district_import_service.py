"""Owner-authorized, auditable import of official India district booking areas.

The import is deliberately separate from ordinary geofence CRUD: it validates
an India-wide, LGD-identified, non-overlapping district coverage set, preserves
existing operating-city directory records, and creates a uniform starting
District FareRule for every active vehicle category. Later Admin changes use
the normal draft/approve/activate fare workflow.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import re
import unicodedata
import uuid
from pathlib import Path
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, BinaryIO, Union

import ijson
from fastapi import HTTPException
from shapely import get_num_coordinates
from shapely.strtree import STRtree
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services.geofence_geometry import (
    MAX_STORED_BOUNDARY_VERTICES,
    validate_boundary_input,
)
from backend.domain.models import (
    AuditLog,
    FareRule,
    GeofenceZone,
    GeofenceZoneAudit,
    MultiCityOperatingConfig,
    VehicleCategory,
)

MAX_COMPRESSED_BYTES = 60 * 1024 * 1024
MAX_DISTRICTS = 1000
MAX_TOTAL_BOUNDARY_VERTICES = 5_000_000
MIN_INDIA_DISTRICTS = 700
SOURCE_LABEL = "Survey of India District Boundary"

# The district GeoJSON's DISTRICT field contains source encoding substitutions for
# 60 rows. This LGD-keyed map was reconciled to the ROMANISED field in the exact,
# checksum-pinned Survey of India archive. Rows with conflicting ROMANISED values
# (AP LGD 28/549 and 28/791) are intentionally excluded.
DISTRICT_DISPLAY_NAME_OVERRIDES_PATH = (
    Path(__file__).resolve().parents[2]
    / "data"
    / "geofences"
    / "india_district_display_name_overrides.json"
)
DISTRICT_DISPLAY_NAME_OVERRIDES_PROVENANCE = {
    "source_archive_sha256": "1712d555e8dfcc6fc976deaecf3754a41b46171d14a2fba1368e197110ee9bf3",
    "source_geojson_gz_sha256": "3133935c1ada328ab3f398234aca1cb75792dd8febad1eb4c38c6fe4879ae802",
}


def _load_district_display_name_overrides() -> dict[tuple[str, str], dict[str, str]]:
    payload = json.loads(DISTRICT_DISPLAY_NAME_OVERRIDES_PATH.read_text(encoding="utf-8"))
    provenance = payload.get("provenance") or {}
    if (
        provenance.get("source_archive_sha256")
        != DISTRICT_DISPLAY_NAME_OVERRIDES_PROVENANCE["source_archive_sha256"]
        or provenance.get("source_geojson_gz_sha256")
        != DISTRICT_DISPLAY_NAME_OVERRIDES_PROVENANCE["source_geojson_gz_sha256"]
    ):
        raise RuntimeError("District display-name override checksums do not match the pinned Survey of India source.")
    records = payload.get("records")
    if not isinstance(records, list) or len(records) != 60:
        raise RuntimeError("Expected exactly 60 verified Survey of India district display-name overrides.")
    overrides = {}
    for record in records:
        state_lgd = str(record.get("state_lgd_code") or "").strip().zfill(2)
        district_lgd = str(record.get("district_lgd_code") or "").strip().zfill(3)
        source_name = str(record.get("source_name") or "").strip()
        display_name = str(record.get("display_name") or "").strip()
        key = (state_lgd, district_lgd)
        if (
            len(state_lgd) != 2
            or len(district_lgd) != 3
            or not source_name
            or not display_name
            or key in overrides
        ):
            raise RuntimeError("District display-name override data contains an invalid or duplicate LGD entry.")
        overrides[key] = {"source_name": source_name, "display_name": display_name}
    return overrides


DISTRICT_DISPLAY_NAME_OVERRIDES = _load_district_display_name_overrides()


def _canonical_district_display_name(state_lgd: str, district_lgd: str, district_name: str) -> str:
    override = DISTRICT_DISPLAY_NAME_OVERRIDES.get((state_lgd, district_lgd))
    if not override:
        return district_name
    if district_name.strip().casefold() != override["source_name"].casefold():
        return district_name
    return override["display_name"]



# Survey of India spelling / historical labels normalized to the product's
# canonical two-letter State/UT codes.
STATE_CODE_ALIASES = {
    "ANDAMAN AND NICOBAR ISLANDS": "AN",
    "ANDHRA PRADESH": "AP",
    "ARUNACHAL PRADESH": "AR",
    "ASSAM": "AS",
    "BIHAR": "BR",
    "CHANDIGARH": "CH",
    "CHHATTISGARH": "CG",
    "DADRA & NAGAR HAVELI & DAMAN & DIU": "DH",
    "DADRA AND NAGAR HAVELI AND DAMAN AND DIU": "DH",
    "DELHI": "DL",
    "GOA": "GA",
    "GUJARAT": "GJ",
    "HARYANA": "HR",
    "HIMACHAL PRADESH": "HP",
    "JAMMU AND KASHMIR": "JK",
    "JHARKHAND": "JH",
    "KARNATAKA": "KA",
    "KERALAM": "KL",
    "KERALA": "KL",
    "LADAKH": "LA",
    "LAKSHADWEEP": "LD",
    "MADHYA PRADESH": "MP",
    "MAHARASHTRA": "MH",
    "MANIPUR": "MN",
    "MEGHALAYA": "ML",
    "MIZORAM": "MZ",
    "NAGALAND": "NL",
    "ODISHA": "OD",
    "ORISSA": "OD",
    "PUDUCHERRY": "PY",
    "PONDICHERRY": "PY",
    "PUNJAB": "PB",
    "RAJASTHAN": "RJ",
    "SIKKIM": "SK",
    "TAMIL NADU": "TN",
    "TELANGANA": "TS",
    "TRIPURA": "TR",
    "UTTAR PRADESH": "UP",
    "UTTARAKHAND": "UK",
    "WEST BENGAL": "WB",
}

TARIFF_TEMPLATE_FIELDS = (
    "base_fare_cents",
    "per_km_cents",
    "per_minute_cents",
    "minimum_fare_cents",
    "cancellation_fee_cents",
    "surge_multiplier",
    "grace_waiting_minutes",
    "per_minute_waiting_cents",
    "shared_discount_percentage",
    "fare_cap_cents",
    "tax_percentage",
    "amenities_fee_cents",
    "inter_area_surcharge_cents",
    "inter_city_surcharge_cents",
    "inter_state_surcharge_cents",
    "outside_area_surcharge_cents",
)


def _norm(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or ""))
    return re.sub(r"[^A-Z0-9]+", " ", raw.upper()).strip()


def _as_lgd(value: Any, label: str, width: int) -> str:
    if value is None:
        raise HTTPException(422, f"India district import is missing {label}.")
    text = str(value).strip()
    if not text or text.upper() in {"NA", "N/A", "NOT AVAILABLE", "NONE", "NULL"}:
        raise HTTPException(422, f"India district import contains a district without an official {label}.")
    # Accept numeric JSON values rendered as 1.0, but never silently invent an ID.
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    if not re.fullmatch(r"\d{1,6}", text):
        raise HTTPException(422, f"India district import contains an invalid official {label}: {text!r}.")
    return text.zfill(width) if len(text) < width else text


def _effective_tariff_templates(rules: list[FareRule], categories: list[VehicleCategory]) -> dict[str, dict[str, Any]]:
    now = datetime.now(timezone.utc)
    by_category: dict[str, list[FareRule]] = defaultdict(list)
    for rule in rules:
        effective_from = rule.effective_from
        effective_until = rule.effective_until
        if effective_from and effective_from.tzinfo is None:
            effective_from = effective_from.replace(tzinfo=timezone.utc)
        if effective_until and effective_until.tzinfo is None:
            effective_until = effective_until.replace(tzinfo=timezone.utc)
        if (
            rule.is_active
            and rule.workflow_status in {"ACTIVE", "APPROVED"}
            and (effective_from is None or effective_from <= now)
            and (effective_until is None or effective_until > now)
            and rule.service_area_id is None
            and rule.city_code is not None
            and rule.district_code is None
        ):
            by_category[rule.category_id].append(rule)

    templates: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for category in categories:
        candidates = by_category.get(category.id, [])
        if not candidates:
            missing.append(f"{category.name} ({category.code})")
            continue
        grouped: dict[tuple[Any, ...], list[FareRule]] = defaultdict(list)
        for rule in candidates:
            signature = tuple(getattr(rule, field) for field in TARIFF_TEMPLATE_FIELDS)
            grouped[signature].append(rule)
        ranked = sorted(
            grouped.items(),
            key=lambda item: (
                -len(item[1]),
                tuple("" if value is None else str(value) for value in item[0]),
            ),
        )
        if len(ranked) > 1 and len(ranked[0][1]) == len(ranked[1][1]):
            raise HTTPException(
                409,
                f"Cannot choose a uniform starting tariff for {category.code}: current active city tariffs are tied. Resolve the category's starting rate in Admin first.",
            )
        representative = sorted(
            ranked[0][1],
            key=lambda rule: (
                rule.effective_from or datetime.min.replace(tzinfo=timezone.utc),
                rule.version,
                rule.created_at or datetime.min.replace(tzinfo=timezone.utc),
                rule.id,
            ),
            reverse=True,
        )[0]
        templates[category.id] = {
            field: getattr(representative, field) for field in TARIFF_TEMPLATE_FIELDS
        }
    if missing:
        raise HTTPException(
            409,
            "No effective starting tariff exists for these active vehicle categories: "
            + ", ".join(missing)
            + ". No district import was applied.",
        )
    return templates


def _hash_compressed_stream(source_stream: BinaryIO) -> str:
    """Hash the compressed upload without holding the event loop during disk I/O."""
    try:
        source_stream.seek(0)
        source_digest = hashlib.sha256()
        compressed_size = 0
        while True:
            chunk = source_stream.read(1024 * 1024)
            if not chunk:
                break
            compressed_size += len(chunk)
            if compressed_size > MAX_COMPRESSED_BYTES:
                raise HTTPException(413, "Compressed India district file exceeds the 60 MiB upload limit.")
            source_digest.update(chunk)
        if compressed_size <= 0:
            raise HTTPException(400, "The uploaded India district GeoJSON.GZ file is empty.")
        source_stream.seek(0)
        return source_digest.hexdigest()
    except HTTPException:
        raise
    except (AttributeError, OSError, ValueError) as exc:
        raise HTTPException(400, "The uploaded GIS file stream is not readable or seekable.") from exc


def _parse_and_validate_district_geojson(
    source_stream: BinaryIO,
    minimum_districts: int,
    minimum_state_count: int,
) -> tuple[list[dict[str, Any]], int, Optional[str], Optional[str]]:
    """CPU-heavy GeoJSON, coordinate, polygon and topology validation.

    This synchronous function is deliberately executed in a worker thread by
    the async service. It performs no database access and owns no async state.
    """
    seen_official_ids: set[tuple[str, str]] = set()
    parsed: list[dict[str, Any]] = []
    geometries: list[Any] = []
    total_boundary_vertices = 0
    source_name: Optional[str] = None
    source_version: Optional[str] = None
    try:
        source_stream.seek(0)
        with gzip.GzipFile(fileobj=source_stream, mode="rb") as gz:
            features = ijson.items(gz, "features.item")
            for feature_number, feature in enumerate(features, start=1):
                if feature_number > MAX_DISTRICTS:
                    raise HTTPException(422, f"India district import exceeds the {MAX_DISTRICTS} district limit.")
                if not isinstance(feature, dict) or not isinstance(feature.get("properties"), dict):
                    raise HTTPException(422, f"District feature {feature_number} has no properties object.")
                props = feature["properties"]
                try:
                    state_lgd = _as_lgd(props.get("state_lgd_code"), "state LGD code", 2)
                    district_lgd = _as_lgd(props.get("district_lgd_code"), "district LGD code", 3)
                    state_name = str(props.get("state_name") or "").strip()
                    district_name = str(props.get("district_name") or "").strip()
                    state_code = next(
                        (code for name, code in STATE_CODE_ALIASES.items() if _norm(name) == _norm(state_name)),
                        None,
                    )
                    if not state_code:
                        raise HTTPException(422, f"State/UT name {state_name!r} is not mapped to India's operating directory.")
                    if not district_name or len(district_name) > 128:
                        raise HTTPException(422, f"District feature {feature_number} has an invalid district_name.")
                    district_name = _canonical_district_display_name(
                        state_lgd, district_lgd, district_name
                    )
                    official_id = (state_lgd, district_lgd)
                    if official_id in seen_official_ids:
                        raise HTTPException(422, f"Duplicate state/district LGD identifier: {state_lgd}/{district_lgd}.")
                    seen_official_ids.add(official_id)
                    geometry_input = feature.get("geometry")
                    normalized_geometry, shapely_geometry = validate_boundary_input(
                        geometry_input,
                        max_vertices=MAX_STORED_BOUNDARY_VERTICES,
                    )
                    if shapely_geometry.geom_type not in {"Polygon", "MultiPolygon"}:
                        raise ValueError("District boundary must be Polygon or MultiPolygon.")
                    total_boundary_vertices += int(get_num_coordinates(shapely_geometry))
                    if total_boundary_vertices > MAX_TOTAL_BOUNDARY_VERTICES:
                        raise HTTPException(
                            422,
                            f"India district import exceeds the {MAX_TOTAL_BOUNDARY_VERTICES:,}-vertex total geometry limit.",
                        )
                    source_name = str(props.get("source") or source_name or SOURCE_LABEL)
                    source_version = str(props.get("source_dataset_version") or source_version or "")
                    geometry_json = json.dumps(
                        normalized_geometry,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    parsed.append({
                        "state_lgd_code": state_lgd,
                        "district_lgd_code": district_lgd,
                        "state_code": state_code,
                        "state_name": state_name,
                        "district_name": district_name,
                        "city_code": None,
                        "district_code": None,
                        "geometry": shapely_geometry,
                        "coordinates_json": geometry_json,
                    })
                    geometries.append(shapely_geometry)
                except HTTPException:
                    raise
                except (TypeError, ValueError, KeyError) as exc:
                    raise HTTPException(422, f"Invalid geometry or identifier in district feature {feature_number}: {exc}") from exc
    except HTTPException:
        raise
    except (OSError, EOFError, UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(422, f"Could not read the compressed district GeoJSON: {exc}") from exc

    if len(parsed) < minimum_districts or len({item["state_code"] for item in parsed}) < minimum_state_count:
        raise HTTPException(
            422,
            f"The uploaded file is not a complete India-wide district set ({len(parsed)} districts across {len({item['state_code'] for item in parsed})} States/UTs). No data was imported.",
        )
    if not source_version:
        raise HTTPException(422, "The district GeoJSON must declare source_dataset_version metadata.")
    if len({(row["state_lgd_code"], row["district_lgd_code"]) for row in parsed}) != len(parsed):
        raise HTTPException(422, "District LGD identifiers are not unique.")

    # Validate topological separation once before opening the write transaction.
    tree = STRtree(geometries)
    for index, geometry in enumerate(geometries):
        for raw_match in tree.query(geometry, predicate="intersects"):
            other_index = int(raw_match)
            if other_index <= index:
                continue
            if geometry.intersection(geometries[other_index]).area > 1e-12:
                left, right = parsed[index], parsed[other_index]
                raise HTTPException(
                    422,
                    "District booking polygons overlap: "
                    f"{left['district_name']} ({left['state_name']}) and "
                    f"{right['district_name']} ({right['state_name']}). No data was imported.",
                )

    # Shapely objects are no longer needed after topology validation. Do not
    # retain hundreds of large GEOS geometries while building SQL rows.
    for item in parsed:
        item.pop("geometry", None)
    geometries.clear()
    return parsed, total_boundary_vertices, source_name, source_version


async def _hash_compressed_stream_off_thread(source_stream: BinaryIO) -> str:
    return await asyncio.to_thread(_hash_compressed_stream, source_stream)


async def _parse_and_validate_district_geojson_off_thread(
    source_stream: BinaryIO,
    minimum_districts: int,
    minimum_state_count: int,
) -> tuple[list[dict[str, Any]], int, Optional[str], Optional[str]]:
    return await asyncio.to_thread(
        _parse_and_validate_district_geojson,
        source_stream,
        minimum_districts,
        minimum_state_count,
    )


class IndiaDistrictImportService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        minimum_districts: int = MIN_INDIA_DISTRICTS,
        minimum_state_count: int = 30,
    ):
        self.db = db
        self.minimum_districts = minimum_districts
        self.minimum_state_count = minimum_state_count

    async def import_geojson_gzip(self, compressed: Union[bytes, BinaryIO], admin_id: str) -> dict[str, Any]:
        """Stream a gzip upload, hashing the compressed bytes without duplicating it in RAM."""
        if compressed is None:
            raise HTTPException(400, "Select the India district GeoJSON.GZ file to import.")
        source_stream: BinaryIO
        if isinstance(compressed, bytes):
            source_stream = io.BytesIO(compressed)
        else:
            source_stream = compressed
        source_sha256 = await _hash_compressed_stream_off_thread(source_stream)

        prior_batch = (await self.db.execute(
            select(GeofenceZoneAudit.id).where(
                GeofenceZoneAudit.action == "OWNER_IMPORT",
                GeofenceZoneAudit.new_state_json.ilike(f'%\"source_sha256\":\"{source_sha256}\"%'),
            ).limit(1)
        )).scalar_one_or_none()
        if prior_batch:
            return {
                "status": "ALREADY_IMPORTED",
                "source_sha256": source_sha256,
                "message": "This exact district-boundary dataset has already been imported; no records were changed.",
            }

        existing_service_areas = int((await self.db.execute(
            select(func.count(GeofenceZone.id)).where(GeofenceZone.zone_type == "SERVICE_AREA")
        )).scalar_one())
        if existing_service_areas:
            raise HTTPException(
                409,
                f"Found {existing_service_areas} existing SERVICE_AREA polygons. The national import will not overwrite or overlap manually configured operational boundaries.",
            )

        categories = (await self.db.execute(
            select(VehicleCategory).where(VehicleCategory.is_active.is_(True)).order_by(VehicleCategory.sort_order)
        )).scalars().all()
        if not categories:
            raise HTTPException(409, "No active vehicle categories exist; district fare defaults cannot be seeded.")
        fare_rules = (await self.db.execute(select(FareRule))).scalars().all()
        templates = _effective_tariff_templates(fare_rules, categories)

        directory_rows = (await self.db.execute(
            select(MultiCityOperatingConfig).order_by(MultiCityOperatingConfig.state_code, MultiCityOperatingConfig.district_code, MultiCityOperatingConfig.city_code)
        )).scalars().all()
        directory_by_state_district: dict[tuple[str, str], list[MultiCityOperatingConfig]] = defaultdict(list)
        existing_codes = {
            str(row.city_code or "").strip().upper()
            for row in directory_rows if row.city_code
        }
        for row in directory_rows:
            if row.state_code and row.district_name:
                directory_by_state_district[
                    (row.state_code.strip().upper(), _norm(row.district_name))
                ].append(row)

        parsed, total_boundary_vertices, source_name, source_version = (
            await _parse_and_validate_district_geojson_off_thread(
                source_stream,
                self.minimum_districts,
                self.minimum_state_count,
            )
        )

        # Retain existing launch city codes for the initial Bihar operating cities.
        for item in parsed:
            candidates = directory_by_state_district.get(
                (item["state_code"], _norm(item["district_name"])), []
            )
            if len(candidates) > 1:
                raise HTTPException(
                    409,
                    f"Multiple existing operating-city entries map to {item['district_name']} ({item['state_name']}); reconcile the directory before importing.",
                )
            if candidates:
                directory = candidates[0]
                if not directory.is_active:
                    raise HTTPException(
                        409,
                        f"Operating directory entry {directory.city_code} is inactive; no area was imported.",
                    )
                item["city_code"] = str(directory.city_code).strip().upper()
                item["district_code"] = str(directory.district_code or f"LGD_{item['state_lgd_code']}_{item['district_lgd_code']}").strip().upper()
            else:
                code = f"LGD_{item['state_lgd_code']}_{item['district_lgd_code']}".upper()
                if code in existing_codes:
                    raise HTTPException(409, f"Generated district city code {code} already exists in the operating directory.")
                item["city_code"] = code
                item["district_code"] = code
                existing_codes.add(code)

        all_district_codes = [item["district_code"] for item in parsed]
        if len(set(all_district_codes)) != len(all_district_codes):
            raise HTTPException(409, "The operating-city directory maps more than one imported boundary to the same district code.")

        now = datetime.now(timezone.utc)
        city_rows_to_add: list[MultiCityOperatingConfig] = []
        zones_to_add: list[GeofenceZone] = []
        fares_to_add: list[FareRule] = []
        audit_rows: list[GeofenceZoneAudit] = []
        district_fare_count = 0

        for item in parsed:
            # Directory data is master data. Existing four launch-city entries
            # are preserved; new districts use the official state/district LGD key.
            if not directory_by_state_district.get((item["state_code"], _norm(item["district_name"]))):
                city_rows_to_add.append(MultiCityOperatingConfig(
                    id=str(uuid.uuid4()),
                    city_code=item["city_code"],
                    city_name=item["district_name"].title(),
                    district_code=item["district_code"],
                    district_name=item["district_name"].title(),
                    state_code=item["state_code"],
                    country="IND",
                    timezone="Asia/Kolkata",
                    tax_rate_percentage=0.0,
                    min_fare_cents=3000,
                    is_active=True,
                ))

            zone_id = str(uuid.uuid4())
            zone = GeofenceZone(
                id=zone_id,
                name=f"{item['district_name'].title()} District",
                city_code=item["city_code"],
                state_code=item["state_code"],
                zone_type="SERVICE_AREA",
                coordinates_json=item["coordinates_json"],
                is_active=True,
                workflow_status="ACTIVE",
                submitted_by=None,
                submitted_at=now,
                reviewed_by=admin_id,
                reviewed_at=now,
                approval_reason=(
                    "Owner-authorized India-wide district booking-area import. "
                    f"Source: {source_name or SOURCE_LABEL}; dataset version {source_version}. "
                    "Initial tariffs copied uniformly per active vehicle category from the "
                    "most common currently effective city tariff; future changes use Admin "
                    "district fare draft, approval and activation."
                ),
                max_trip_distance_km=1000.0,
                allow_cross_area_trips=True,
                allow_inter_city_trips=True,
                allow_inter_state_trips=True,
                outside_destination_policy="DENY",
                max_outside_drop_distance_km=None,
            )
            zones_to_add.append(zone)
            audit_rows.append(GeofenceZoneAudit(
                id=str(uuid.uuid4()),
                zone_id=zone_id,
                admin_user_id=admin_id,
                action="OWNER_IMPORT",
                previous_state_json=None,
                new_state_json=json.dumps({
                    "owner_authorized_import": True,
                    "source": source_name or SOURCE_LABEL,
                    "source_dataset_version": source_version,
                    "source_sha256": source_sha256,
                    "state_lgd_code": item["state_lgd_code"],
                    "district_lgd_code": item["district_lgd_code"],
                    "district_code": item["district_code"],
                    "workflow_status": "ACTIVE",
                    "is_active": True,
                }, ensure_ascii=False, separators=(",", ":")),
                created_at=now,
            ))
            for category in categories:
                values = templates[category.id]
                fares_to_add.append(FareRule(
                    id=str(uuid.uuid4()),
                    category_id=category.id,
                    city_code=None,
                    service_area_id=None,
                    district_code=item["district_code"],
                    version=1,
                    **values,
                    is_active=True,
                    effective_from=now,
                    effective_until=None,
                    created_by=admin_id,
                    created_at=now,
                    workflow_status="ACTIVE",
                    approved_by=admin_id,
                    approved_at=now,
                    approval_reason=(
                        f"Owner-authorized uniform India-wide starting tariff. "
                        f"Source category template: {category.code}; source dataset {source_version}."
                    ),
                ))
                district_fare_count += 1

        # No partial imports: directory, polygons, tariffs and audit are committed
        # together. Existing tariff and directory rows are not rewritten.
        self.db.add_all(city_rows_to_add)
        self.db.add_all(zones_to_add)
        self.db.add_all(fares_to_add)
        # The database enforces geofence_zone_audits.zone_id -> geofence_zones.id,
        # but the ORM mappings do not declare a relationship/FK for unit-of-work
        # dependency ordering. Flush the parent zones before adding their audits;
        # this remains inside the same transaction, so the import is still atomic.
        await self.db.flush()
        self.db.add_all(audit_rows)
        self.db.add(AuditLog(
            id=str(uuid.uuid4()),
            actor_id=admin_id,
            actor_role="admin",
            action="INDIA_DISTRICT_BULK_IMPORT",
            target_resource="geofence_zones",
            target_id=source_sha256,
            status="SUCCESS",
            metadata_json=json.dumps({
                "owner_authorized": True,
                "source": source_name or SOURCE_LABEL,
                "source_dataset_version": source_version,
                "source_sha256": source_sha256,
                "district_count": len(parsed),
                "state_ut_count": len({item["state_code"] for item in parsed}),
                "boundary_vertices": total_boundary_vertices,
                "directory_entries_created": len(city_rows_to_add),
                "service_areas_created": len(zones_to_add),
                "default_district_fare_rules_created": district_fare_count,
                "active_categories": [category.code for category in categories],
                "starting_tariffs": {
                    category.code: {
                        "base_fare_cents": templates[category.id]["base_fare_cents"],
                        "per_km_cents": templates[category.id]["per_km_cents"],
                        "per_minute_cents": templates[category.id]["per_minute_cents"],
                        "minimum_fare_cents": templates[category.id]["minimum_fare_cents"],
                    }
                    for category in categories
                },
                "excluded_source_records": "Disputed or missing official LGD identifier rows are not included in the validated 779-feature source file.",
            }, ensure_ascii=False, separators=(",", ":")),
        ))
        try:
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise

        return {
            "status": "IMPORTED",
            "source": source_name or SOURCE_LABEL,
            "source_dataset_version": source_version,
            "source_sha256": source_sha256,
            "districts_imported": len(parsed),
            "states_and_union_territories": len({item["state_code"] for item in parsed}),
            "boundary_vertices": total_boundary_vertices,
            "directory_entries_created": len(city_rows_to_add),
            "service_areas_activated": len(zones_to_add),
            "default_district_fare_rules_created": district_fare_count,
            "vehicle_categories": [category.code for category in categories],
            "starting_tariffs": {
                category.code: {
                    "base_fare_rupees": round(templates[category.id]["base_fare_cents"] / 100.0, 2),
                    "per_km_rupees": round(templates[category.id]["per_km_cents"] / 100.0, 2),
                    "per_minute_rupees": round(templates[category.id]["per_minute_cents"] / 100.0, 2),
                    "minimum_fare_rupees": round(templates[category.id]["minimum_fare_cents"] / 100.0, 2),
                    "tax_percentage": templates[category.id]["tax_percentage"],
                }
                for category in categories
            },
            "pricing": "Same starting tariff per vehicle category in every imported district; later district and service-area changes use Admin fare governance.",
            "cross_district_calculation": "Road-route distance and duration are allocated to every traversed district; each district's rate is applied only to its route segment.",
            "message": "India-wide district booking areas and uniform starting district tariffs were imported atomically.",
        }
