"""
Location & Maps API Routes.
Exposes Features 426-446 for Customer and Chauffeur mobile apps and web clients.
"""
import gzip
import json
import math
from pathlib import Path
import zlib
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Body, Query, HTTPException, status, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.integrations.maps.provider import get_maps_provider
from backend.api.deps import get_current_user, get_current_driver, get_current_admin
from backend.domain.models import User, Ride, CustomerProfile, DriverProfile, EmergencyAlert, RoadRestriction
from backend.application.services.location_ops_service import LocationOpsService
from backend.application.services.mapbox_modular_services import MapSearchService
from backend.application.services.verified_places_service import (
    delete_verified_place,
    list_verified_places,
    seed_baseline_places,
    upsert_verified_place,
)
from backend.infrastructure.database.session import get_db

router = APIRouter(prefix="/location", tags=["Location & Maps"])


_BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ = (
    Path(__file__).resolve().parents[2]
    / "data"
    / "geofences"
    / "bihar"
    / "soi_display"
    / "bihar_38_districts_display_epsg4326.geojson.gz"
)


_BIHAR_SUBDISTRICT_DISPLAY_ASSET_DIR = (
    Path(__file__).resolve().parents[2]
    / "data"
    / "geofences"
    / "bihar"
    / "soi_subdistrict_display"
)
_BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_PARTS = tuple(
    _BIHAR_SUBDISTRICT_DISPLAY_ASSET_DIR
    / f"bihar_534_subdistricts_display_epsg4326.geojson.gz.part-{index:02d}"
    for index in range(1, 8)
)


_BIHAR_SUBDISTRICT_DISTRICTS = {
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
_BIHAR_SUBDISTRICT_CODES_BY_DISTRICT = {
    district_code: {
        f"{code:05d}" for code in range(first_code, last_code + 1)
    }
    for district_code, (_, first_code, last_code) in _BIHAR_SUBDISTRICT_DISTRICTS.items()
}
_BIHAR_SUBDISTRICT_NAMES_BY_DISTRICT = {
    district_code: name
    for district_code, (name, _, _) in _BIHAR_SUBDISTRICT_DISTRICTS.items()
}
_BIHAR_SUBDISTRICT_COUNTS_BY_DISTRICT = {
    district_code: len(codes)
    for district_code, codes in _BIHAR_SUBDISTRICT_CODES_BY_DISTRICT.items()
}


def _promote_samastipur_simplified_ring_for_display(payload: bytes) -> bytes:
    """Fill Samastipur only when its simplified source line is a valid ring.

    The committed source asset deliberately preserves the invalid source
    polygon as linework. At the 1 km cartographic simplification already
    applied by the generator, that line may become a closed, simple ring. Only
    then can it be converted to a valid display Polygon without moving any
    boundary coordinate. Otherwise the safe outline-only representation stays.
    """
    try:
        from shapely.geometry import Polygon, mapping, shape

        document = json.loads(payload)
        matches = [
            feature for feature in document.get("features", [])
            if str(feature.get("properties", {}).get("district_lgd", "")) == "221"
        ]
        if len(matches) != 1:
            return payload

        feature = matches[0]
        properties = feature.get("properties", {})
        if properties.get("render_mode") != "OUTLINE_ONLY":
            return payload

        source_line = shape(feature.get("geometry"))
        if (
            source_line.geom_type != "LineString"
            or not source_line.is_ring
            or not source_line.is_simple
        ):
            return payload

        display_polygon = Polygon(source_line.coords)
        if (
            display_polygon.is_empty
            or display_polygon.area <= 0
            or display_polygon.geom_type != "Polygon"
            or not display_polygon.is_valid
            or not source_line.equals(display_polygon.boundary)
        ):
            return payload

        properties["source_geometry_status"] = properties.get("geometry_status")
        properties["geometry_status"] = "INVALID_SOURCE_SIMPLIFIED_RING_VALID_FOR_DISPLAY"
        properties["render_mode"] = "POLYGON"
        properties["display_geometry_method"] = (
            "POLYGON_FROM_CLOSED_SIMPLE_SIMPLIFIED_SOURCE_RING"
        )
        properties["display_boundary_unchanged"] = True
        feature["geometry"] = mapping(display_polygon)

        metadata = document.setdefault("source_metadata", {})
        metadata["samastipur_display_promotion"] = {
            "district_lgd": "221",
            "status": "PROMOTED_TO_POLYGON",
            "method": "Polygon from the already simplified closed, simple source ring",
            "closed_ring": True,
            "simple_ring": True,
            "valid_polygon": True,
            "boundary_unchanged": True,
            "operational_use_allowed": False,
        }
        metadata["note"] = (
            "Display reference only. The raw source asset preserves the invalid "
            "Samastipur polygon as outline-only linework. The API promotes that "
            "already simplified ring to a display Polygon only when it is closed "
            "and simple, the Polygon is valid, and its boundary is exactly equal "
            "to the source linework. Otherwise Samastipur remains outline-only. "
            "Never use this dataset for serviceability, fare selection, dispatch, "
            "geofence activation or legal jurisdiction decisions."
        )
        return json.dumps(
            document, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except Exception:
        # Keep the original linework if parsing or geometry validation fails.
        return payload


@router.get("/bihar/district-boundaries", include_in_schema=True)
async def get_bihar_district_display_boundaries():
    """Return Bihar district references for Admin Map display only.

    Samastipur is promoted from simplified linework to a polygon only when its
    ring passes closed/simple/valid and unchanged-boundary checks. This remains
    cartographic reference data, never operational service-area geometry.
    Booking, fare, dispatch, and geofence activation continue to use reviewed,
    approved database service areas.
    """
    try:
        payload = gzip.decompress(_BIHAR_DISTRICT_DISPLAY_GEOJSON_GZ.read_bytes())
        payload = _promote_samastipur_simplified_ring_for_display(payload)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Bihar district display reference is unavailable.",
        ) from exc
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Bihar district display reference could not be read.",
        ) from exc

    return Response(
        content=payload,
        media_type="application/geo+json",
        headers={
            "Cache-Control": "public, max-age=86400, stale-while-revalidate=3600",
            "X-Geo-Reference-Only": "true",
            "X-Operational-Use-Allowed": "false",
        },
    )


@router.get("/bihar/subdistrict-boundaries", include_in_schema=True)
async def get_bihar_subdistrict_display_boundaries():
    """Return all 534 Bihar subdistrict reference polygons for Admin Map display only.

    This layer is not an operational geofence source. It is intentionally
    disconnected from booking, serviceability, fares, dispatch and activation.
    """
    try:
        # Join raw binary chunks; avoid Base64 expansion and text decoding.
        compressed = b"".join(part.read_bytes() for part in _BIHAR_SUBDISTRICT_DISPLAY_GEOJSON_GZ_PARTS)
        payload = gzip.decompress(compressed)
        document = json.loads(payload)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Bihar subdistrict display reference is unavailable.",
        ) from exc
    except (OSError, ValueError, EOFError, zlib.error, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Bihar subdistrict display reference could not be read.",
        ) from exc

    metadata = document.get("source_metadata", {}) if isinstance(document, dict) else {}
    features = document.get("features") if isinstance(document, dict) else None
    if (
        not isinstance(document, dict)
        or not isinstance(metadata, dict)
        or document.get("type") != "FeatureCollection"
        or metadata.get("source_layer") != "Subdistrict_Boundary"
        or metadata.get("target_crs") != "EPSG:4326"
        or metadata.get("state_lgd") != "10"
        or metadata.get("district_count") != 38
        or metadata.get("subdistrict_count") != 534
        or metadata.get("subdistrict_counts_by_district_lgd") != _BIHAR_SUBDISTRICT_COUNTS_BY_DISTRICT
        or metadata.get("district_names_by_lgd") != _BIHAR_SUBDISTRICT_NAMES_BY_DISTRICT
        or metadata.get("operational_use_allowed") is not False
        or not isinstance(features, list)
        or len(features) != 534
        or not isinstance(document.get("bbox"), list)
        or len(document["bbox"]) != 4
        or not all(
            isinstance(value, (int, float)) and math.isfinite(value)
            for value in document["bbox"]
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Bihar subdistrict reference failed its 534-feature / 38-district display-only data contract.",
        )

    received_by_district: dict[str, set[str]] = {
        district_code: set()
        for district_code in _BIHAR_SUBDISTRICT_CODES_BY_DISTRICT
    }
    for feature in features:
        if not isinstance(feature, dict) or not isinstance(feature.get("geometry"), dict):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Bihar subdistrict reference contains an invalid feature.",
            )
        properties = feature.get("properties", {})
        if not isinstance(properties, dict):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Bihar subdistrict reference contains invalid feature properties.",
            )
        district_code = str(properties.get("district_lgd", ""))
        code = str(properties.get("subdistrict_lgd", ""))
        if (
            district_code not in received_by_district
            or code not in _BIHAR_SUBDISTRICT_CODES_BY_DISTRICT[district_code]
            or code in received_by_district[district_code]
            or properties.get("district") != _BIHAR_SUBDISTRICT_NAMES_BY_DISTRICT[district_code]
            or not isinstance(properties.get("subdistrict"), str)
            or not properties["subdistrict"].strip()
            or properties.get("state") != "Bihar"
            or properties.get("state_lgd") != "10"
            or properties.get("operational_use_allowed") is not False
            or properties.get("subdistrict_type_status") != "NOT_SPECIFIED_IN_SOURCE"
            or properties.get("subdistrict_type") is not None
            or feature.get("geometry", {}).get("type") not in ("Polygon", "MultiPolygon")
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Bihar subdistrict reference contains an invalid identity, geometry type, or use flag.",
            )
        received_by_district[district_code].add(code)

    if any(
        received_by_district[district_code] != expected_codes
        for district_code, expected_codes in _BIHAR_SUBDISTRICT_CODES_BY_DISTRICT.items()
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Bihar subdistrict reference is missing one or more of the 534 expected Bihar LGD units.",
        )

    return Response(
        content=payload,
        media_type="application/geo+json",
        headers={
            "Cache-Control": "public, max-age=86400, stale-while-revalidate=3600",
            "X-Geo-Reference-Only": "true",
            "X-Operational-Use-Allowed": "false",
        },
    )


class ReverseGeocodePayload(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class PlaceDetailsPayload(BaseModel):
    place_id: str = Field(min_length=1, max_length=256)
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)


class SnapPointPayload(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class LocationEligibilityPayload(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    destination_latitude: Optional[float] = Field(None, ge=-90, le=90)
    destination_longitude: Optional[float] = Field(None, ge=-180, le=180)
    radius_km: float = Field(15.0, ge=1.0, le=100.0)


class QualityFeedbackPayload(BaseModel):
    rating: int = Field(ge=1, le=5)
    issue_code: str
    provider_mode: str = Field("MAPBOX_GEOCODING", max_length=32)
    coordinates_verified: bool = False


class SavedPinPayload(BaseModel):
    label: str = Field(min_length=2, max_length=80)
    address: str = Field(min_length=3, max_length=255)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    pin_type: str = "PICKUP"
    entrance_notes: Optional[str] = Field(None, max_length=255)
    entrance_code: Optional[str] = Field(None, max_length=32)


class BatteryOptimizationPayload(BaseModel):
    mode: str = Field("ADAPTIVE", pattern="^(ADAPTIVE|HIGH_PERFORMANCE|BATTERY_SAVER)$")
    stationary_interval_sec: int = Field(30, ge=5, le=300)
    city_interval_sec: int = Field(10, ge=2, le=60)
    highway_interval_sec: int = Field(5, ge=1, le=30)
    displacement_threshold_m: float = Field(15.0, ge=1.0, le=100.0)


class IsochronePayload(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    travel_time_minutes: int = Field(15, ge=3, le=60)


class AddressValidationPayload(BaseModel):
    address_line: str = Field(min_length=3, max_length=500)
    locality: Optional[str] = Field(None, max_length=120)
    postal_code: Optional[str] = Field(None, max_length=12)


class CoordinateItem(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class SnapPathPayload(BaseModel):
    points: List[CoordinateItem] = Field(min_length=1, max_length=100)


# =============================================================================
# 426. LIVE MAP PROVIDER HEALTH CHECK
# =============================================================================
@router.get("/provider-health")
async def maps_provider_health(db: AsyncSession = Depends(get_db)):
    return await LocationOpsService(db).get_live_map_provider_health()


# =============================================================================
# AUTOCOMPLETE & 428. PLACE COORDINATE VERIFICATION
# =============================================================================
@router.get("/autocomplete")
async def autocomplete(
    q: str = Query(..., min_length=1, description="Search landmark or address query"),
    proximity_lat: Optional[float] = Query(None, ge=-90, le=90),
    proximity_lng: Optional[float] = Query(None, ge=-180, le=180),
    session_token: Optional[str] = Query(None, max_length=128),
    place_type: Optional[str] = Query(None, max_length=32),
    limit: int = Query(20, ge=1, le=25),
    db: AsyncSession = Depends(get_db),
):
    prox = (proximity_lat, proximity_lng) if (proximity_lat is not None and proximity_lng is not None) else None
    search_service = MapSearchService()
    results = await search_service.search_places(
        q,
        proximity=prox,
        session_token=session_token,
        place_type=place_type,
        limit=limit,
        db=db,
    )
    provider = get_maps_provider()
    if not results:
        results = await provider.autocomplete_places(q, proximity=prox, session_token=session_token)
    health = provider.provider_health()
    return {
        "query": q,
        "results": results,
        "count": len(results),
        "provider_mode": health.get("provider", "OPENSTREETMAP_SELF_HOSTED"),
        "provider_status": health.get("status", "OPERATIONAL"),
        "disclosure": "Place suggestions require coordinate verification prior to ride dispatch."
    }


@router.post("/place-details")
async def verify_place_details(payload: PlaceDetailsPayload, db: AsyncSession = Depends(get_db)):
    if payload.latitude is None or payload.longitude is None:
        raise HTTPException(status_code=422, detail="Explicit latitude and longitude are required for place verification.")
    return await LocationOpsService(db).verify_place_coordinates(payload.place_id, payload.latitude, payload.longitude)


# =============================================================================
# 427. ADDRESS AUTOCOMPLETE QUALITY FEEDBACK
# =============================================================================
@router.post("/address-quality-feedback")
async def submit_address_quality_feedback(
    payload: QualityFeedbackPayload,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).record_quality_feedback(user.id, payload.model_dump())


# =============================================================================
# 429. SAVED PICKUP PINS & ENTRANCES
# =============================================================================
@router.get("/saved-pins")
async def list_saved_location_pins(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await LocationOpsService(db).list_pins(user.id)


@router.post("/saved-pins")
async def save_location_pin(
    payload: SavedPinPayload,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).save_pin(user.id, payload.model_dump())


@router.put("/saved-pins/{pin_id}")
async def update_saved_location_pin(
    pin_id: str,
    payload: SavedPinPayload,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).update_pin(user.id, pin_id, payload.model_dump())


@router.delete("/saved-pins/{pin_id}")
async def delete_location_pin(pin_id: str, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await LocationOpsService(db).delete_pin(user.id, pin_id)


# =============================================================================
# 430. BUILDING ENTRANCE PINS
# =============================================================================
@router.get("/building-entrances")
async def get_building_entrances(
    latitude: float = Query(..., ge=-90, le=90),
    longitude: float = Query(..., ge=-180, le=180),
    place_name: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).get_building_entrances(latitude, longitude, place_name)


# =============================================================================
# 431. AIRPORT PICKUP ZONE GUIDANCE
# =============================================================================
@router.get("/airport-pickup-guidance")
async def get_airport_pickup_guidance(
    airport_code: str = Query("DEL", min_length=3, max_length=10),
    terminal: Optional[str] = Query("T3", max_length=10)
):
    return LocationOpsService.get_airport_guidance(airport_code, terminal)


# =============================================================================
# 432. PICKUP PIN SNAPPING TO ROADS
# =============================================================================
@router.post("/snap-to-road")
async def snap_pickup_to_road(payload: SnapPointPayload, db: AsyncSession = Depends(get_db)):
    return await LocationOpsService(db).snap_pickup_to_road(payload.latitude, payload.longitude)


# =============================================================================
# 433. MAP ATTRIBUTION AND PROVIDER DISCLOSURE
# =============================================================================
@router.get("/attribution")
async def get_map_attribution():
    return LocationOpsService.get_map_attribution_disclosure()


# =============================================================================
# 434. ROUTE ALTERNATIVE COMPARISON
# =============================================================================
@router.get("/route-alternatives")
async def get_route_alternatives(
    origin_lat: float = Query(..., ge=-90, le=90),
    origin_lng: float = Query(..., ge=-180, le=180),
    dest_lat: float = Query(..., ge=-90, le=90),
    dest_lng: float = Query(..., ge=-180, le=180),
    vehicle_class: str = Query("E_RICKSHAW", min_length=1, max_length=32),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).get_route_alternatives(
        origin_lat, origin_lng, dest_lat, dest_lng, vehicle_class=vehicle_class
    )


# =============================================================================
# 435. TRAFFIC-AWARE ETA REFRESH
# =============================================================================
@router.get("/eta-refresh")
async def refresh_eta(
    origin_lat: float = Query(..., ge=-90, le=90),
    origin_lng: float = Query(..., ge=-180, le=180),
    dest_lat: float = Query(..., ge=-90, le=90),
    dest_lng: float = Query(..., ge=-180, le=180),
    ride_id: Optional[str] = Query(None),
    vehicle_class: str = Query("E_RICKSHAW", min_length=1, max_length=32),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).refresh_traffic_aware_eta(
        origin_lat,
        origin_lng,
        dest_lat,
        dest_lng,
        ride_id,
        vehicle_class=vehicle_class,
    )


# =============================================================================
# 436. ROAD CLOSURE AND RESTRICTION AWARENESS
# =============================================================================
@router.get("/road-restrictions")
async def list_road_restrictions(
    latitude: float = Query(28.6139, ge=-90, le=90),
    longitude: float = Query(77.2090, ge=-180, le=180),
    radius_km: float = Query(25.0, ge=1.0, le=100.0),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).list_road_restrictions(latitude, longitude, radius_km)


class RoadRestrictionCreatePayload(BaseModel):
    title: str = Field(..., min_length=2, max_length=128)
    description: str = Field(..., max_length=512)
    restriction_type: str = Field("ROAD_CLOSURE")
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    radius_meters: float = Field(500.0, ge=10, le=50000)


async def _ensure_ride_telemetry_access(db: AsyncSession, ride_id: str, current_user: User) -> Ride:
    from sqlalchemy import select
    ride = await db.get(Ride, ride_id)
    if not ride:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")
    role = (current_user.role or "").strip().lower()
    if role in ("admin", "superadmin", "super administrator"):
        return ride
    cust = (await db.execute(select(CustomerProfile).where(CustomerProfile.user_id == current_user.id))).scalar_one_or_none()
    if cust and ride.customer_id == cust.id:
        return ride
    drv = (await db.execute(select(DriverProfile).where(DriverProfile.user_id == current_user.id))).scalar_one_or_none()
    if drv and ride.assigned_driver_id == drv.id:
        return ride
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to this ride's telemetry.")


@router.post("/road-restrictions")
async def create_road_restriction(
    payload: RoadRestrictionCreatePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import RoadRestriction
    restriction = RoadRestriction(
        title=payload.title,
        description=payload.description,
        restriction_type=payload.restriction_type,
        latitude=payload.latitude,
        longitude=payload.longitude,
        radius_meters=payload.radius_meters,
        is_active=True
    )
    db.add(restriction)
    await db.commit()
    await db.refresh(restriction)
    return {
        "status": "CREATED",
        "id": restriction.id,
        "title": restriction.title,
        "restriction_type": restriction.restriction_type
    }


@router.delete("/road-restrictions/{restriction_id}")
async def delete_road_restriction(
    restriction_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    stmt = select(RoadRestriction).where(RoadRestriction.id == restriction_id)
    rec = (await db.execute(stmt)).scalar_one_or_none()
    if not rec:
        raise HTTPException(404, "Road restriction not found")
    await db.delete(rec)
    await db.commit()
    return {"status": "DELETED", "id": restriction_id}


class RoadRestrictionClearReportPayload(BaseModel):
    notes: Optional[str] = Field(None, max_length=255)


@router.post("/road-restrictions/{restriction_id}/report-cleared")
async def report_road_restriction_cleared(
    restriction_id: str,
    payload: Optional[RoadRestrictionClearReportPayload] = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Allows authenticated drivers/users to report that a road restriction has cleared."""
    rec = (
        await db.execute(select(RoadRestriction).where(RoadRestriction.id == restriction_id))
    ).scalar_one_or_none()
    if not rec:
        raise HTTPException(status_code=404, detail="Road restriction not found.")

    now = datetime.now(timezone.utc)
    rec.is_active = False
    rec.ends_at = now
    if payload and payload.notes and payload.notes.strip():
        suffix = f" [Cleared report: {payload.notes.strip()}]"
        rec.description = (rec.description + suffix)[:512]
    await db.commit()
    await db.refresh(rec)
    return {
        "status": "REPORTED_CLEARED",
        "id": rec.id,
        "is_active": rec.is_active,
        "reported_by": current_user.id,
        "cleared_at": rec.ends_at.isoformat() if rec.ends_at else now.isoformat(),
    }


# =============================================================================
# 437. SERVICE AREA BOUNDARY CHECK & 438. OUT-OF-ZONE EXPLANATION
# =============================================================================
@router.post("/eligibility")
async def check_service_eligibility(
    payload: LocationEligibilityPayload,
    db: AsyncSession = Depends(get_db)
):
    if (payload.destination_latitude is None) != (payload.destination_longitude is None):
        raise HTTPException(422, "Provide both destination coordinates or neither.")
    return await LocationOpsService(db).check_eligibility(
        payload.latitude, payload.longitude,
        payload.destination_latitude, payload.destination_longitude,
        payload.radius_km
    )


# =============================================================================
# 442. LOCATION ACCURACY INDICATOR
# =============================================================================
@router.get("/accuracy-advice")
async def get_location_accuracy_advice(
    accuracy_m: float = Query(..., ge=0, le=5000)
):
    return LocationOpsService.evaluate_location_accuracy(accuracy_m)


# =============================================================================
# 443. GPS PERMISSION RECOVERY GUIDE
# =============================================================================
@router.get("/gps-recovery-guide")
async def get_gps_recovery_guide():
    return LocationOpsService.get_gps_permission_recovery_guide()


# =============================================================================
# 445. BATTERY OPTIMIZATION CONFIG
# =============================================================================
@router.get("/battery-optimization-config")
async def get_battery_optimization_config(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).get_battery_optimization_config()


@router.put("/battery-optimization-config")
async def update_battery_optimization_config(
    payload: BatteryOptimizationPayload,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return await LocationOpsService(db).update_battery_optimization_config(None, payload.model_dump())


# =============================================================================
# 446. OFFLINE MAP AREA CACHING
# =============================================================================
@router.get("/offline-cache-package")
async def get_offline_cache_package(
    region_code: str = Query("GLOBAL", min_length=2, max_length=20)
):
    return LocationOpsService.get_offline_cache_package(region_code)


# =============================================================================
# REVERSE GEOCODE & STANDARD ROUTE
# =============================================================================
@router.post("/reverse-geocode")
async def reverse_geocode(payload: ReverseGeocodePayload):
    provider = get_maps_provider()
    address = await provider.reverse_geocode(payload.latitude, payload.longitude)
    return {
        "latitude": payload.latitude,
        "longitude": payload.longitude,
        "formatted_address": address
    }


@router.get("/route")
async def get_route(
    origin_lat: float = Query(..., ge=-90, le=90),
    origin_lng: float = Query(..., ge=-180, le=180),
    dest_lat: float = Query(..., ge=-90, le=90),
    dest_lng: float = Query(..., ge=-180, le=180),
    vehicle_class: str = Query("E_RICKSHAW", min_length=1, max_length=32),
):
    """Legacy-compatible route response backed only by the matching OSM vehicle profile."""
    from backend.application.services.mapbox_modular_services import MapRoutingService
    from backend.application.services.vehicle_routing import resolve_vehicle_class

    resolved_vehicle_class = resolve_vehicle_class(vehicle_class)
    expected_provider = f"VALHALLA_OSM_{resolved_vehicle_class.upper()}"
    route = await MapRoutingService().calculate_route(
        origin=(origin_lat, origin_lng),
        destination=(dest_lat, dest_lng),
        alternatives=False,
        allow_estimated_fallback=False,
        vehicle_class=resolved_vehicle_class,
    )
    points = route.get("points") if isinstance(route, dict) else None
    if (
        not isinstance(route, dict)
        or route.get("success") is not True
        or route.get("provider") != expected_provider
        or not isinstance(points, list)
        or len(points) < 2
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="A verified road route is unavailable for this vehicle. No straight-line route was generated.",
        )

    return {
        **route,
        "vehicle_class": resolved_vehicle_class,
        "points": points,
        "restriction_coverage": "OSM access and vehicle restrictions applied where the source road data contains them.",
        "attribution": route.get("attribution") or "© OpenStreetMap contributors",
    }


# =============================================================================
# MAPBOX & OSRM ISOCHRONES, ADDRESS VALIDATION & ROADS PATH SNAPPING
# =============================================================================
@router.post("/isochrone")
async def compute_isochrone(
    payload: IsochronePayload,
    vehicle_class: str = Query("E_RICKSHAW", min_length=1, max_length=32),
):
    """Compute road-network reachability using the requested OSM vehicle-costing profile."""
    from backend.application.services.vehicle_routing import resolve_vehicle_class
    resolved_vehicle_class = resolve_vehicle_class(vehicle_class)
    result = await get_maps_provider().get_isochrone(
        origin_lat=payload.latitude,
        origin_lng=payload.longitude,
        travel_time_minutes=payload.travel_time_minutes,
        vehicle_class=resolved_vehicle_class,
    )
    if result.get("success") is not True or not result.get("polygon"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=result.get("error") or "Vehicle-aware road isochrone is unavailable.",
        )
    return result


@router.post("/validate-address")
async def validate_address_accuracy(payload: AddressValidationPayload):
    """
    Validates delivery/pickup address using Mapbox / OpenStreetMap geocoding providers.
    Returns deliverability verdict, standardized postal address, and verified coordinates.
    """
    provider = get_maps_provider()
    return await provider.validate_address(
        address_line=payload.address_line,
        locality=payload.locality,
        postal_code=payload.postal_code
    )


@router.post("/snap-path")
async def snap_gps_path(payload: SnapPathPayload):
    """
    Snaps a sequence of GPS breadcrumb coordinates to the nearest road network via Mapbox / OSRM map matching.
    """
    provider = get_maps_provider()
    raw_pts = [{"latitude": p.latitude, "longitude": p.longitude} for p in payload.points]
    snapped = await provider.snap_path(raw_pts)
    verified_snap = bool(
        isinstance(snapped, list)
        and len(snapped) == len(raw_pts)
        and any(
            isinstance(point, dict)
            and point.get("provider_verified") is True
            and point.get("original") is not True
            for point in snapped
        )
    )
    if not verified_snap:
        # Base provider returns the untouched GPS breadcrumbs. Do not label them
        # as road-matched or imply that map matching has occurred.
        return {
            "snapped_points": raw_pts,
            "count": len(raw_pts),
            "is_snapped": False,
            "provider_mode": "RAW_GPS_UNSNAPPED",
            "message": "No verified vehicle-aware map-matching service is configured; original GPS points were preserved.",
        }
    return {
        "snapped_points": snapped,
        "count": len(snapped),
        "is_snapped": True,
        "provider_mode": "VERIFIED_ROAD_MAP_MATCHING",
    }


@router.get("/navigation-guidance")
async def get_navigation_guidance(
    origin_lat: float = Query(..., ge=-90, le=90),
    origin_lng: float = Query(..., ge=-180, le=180),
    dest_lat: float = Query(..., ge=-90, le=90),
    dest_lng: float = Query(..., ge=-180, le=180),
    ride_id: Optional[str] = Query(None, min_length=1, max_length=36),
    current_user: User = Depends(get_current_driver),
    db: AsyncSession = Depends(get_db),
):
    """Vehicle-aware turn-by-turn guidance; reroutes retain the ride's booked vehicle class."""
    vehicle_class = "car"
    if ride_id:
        ride = await db.get(Ride, ride_id)
        if not ride:
            raise HTTPException(status_code=404, detail="Active ride not found.")
        driver_result = await db.execute(
            select(DriverProfile).where(DriverProfile.user_id == current_user.id)
        )
        driver = driver_result.scalar_one_or_none()
        if not driver or ride.assigned_driver_id != driver.id:
            raise HTTPException(status_code=403, detail="This ride is not assigned to the current driver.")
        from backend.application.services.vehicle_routing import resolve_vehicle_class_for_category
        vehicle_class = await resolve_vehicle_class_for_category(db, ride.vehicle_category_id)

    from backend.application.services.mapbox_modular_services import MapRoutingService
    route = await MapRoutingService().calculate_route(
        origin=(origin_lat, origin_lng),
        destination=(dest_lat, dest_lng),
        alternatives=False,
        allow_estimated_fallback=False,
        vehicle_class=vehicle_class,
    )
    points = route.get("points", []) if isinstance(route, dict) else []
    valid_road = (
        isinstance(route, dict)
        and route.get("success")
        and isinstance(points, list)
        and len(points) >= 2
        and route.get("provider") != "GEODESIC_DIRECT_ESTIMATE"
    )
    if not valid_road:
        return {
            "success": False,
            "provider_mode": "NO_ROAD_ROUTE",
            "vehicle_class": vehicle_class,
            "error": route.get("error") if isinstance(route, dict) else "Road routing unavailable.",
            "distance_km": 0.0,
            "duration_minutes": 0.0,
            "polyline": "",
            "points": [],
            "steps": [],
        }
    return {
        "success": True,
        "provider_mode": route.get("provider"),
        "vehicle_class": vehicle_class,
        "attribution": route.get("attribution") or "© Mapbox",
        "distance_km": route.get("distance_km", 0.0),
        "duration_minutes": route.get("duration_minutes", 0.0),
        "polyline": route.get("polyline", ""),
        "points": points,
        "steps": route.get("steps", []),
    }



# =============================================================================
# MAPBOX MATRIX API: MULTI-POINT ETA & DRIVER DISPATCH
# =============================================================================
class MatrixPayload(BaseModel):
    origins: List[CoordinateItem] = Field(min_length=1, max_length=25)
    destinations: List[CoordinateItem] = Field(min_length=1, max_length=25)


@router.post("/matrix")
async def calculate_distance_matrix(
    payload: MatrixPayload,
    vehicle_class: str = Query("E_RICKSHAW", min_length=1, max_length=32),
):
    """Return a vehicle-aware OSM matrix; never replace missing road paths with Haversine."""
    from backend.application.services.vehicle_routing import resolve_vehicle_class
    from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

    result = await ValhallaRoutingService().get_matrix(
        [(point.latitude, point.longitude) for point in payload.origins],
        [(point.latitude, point.longitude) for point in payload.destinations],
        vehicle_class=vehicle_class,
    )
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=result.get("error") or "Vehicle-aware OSM distance matrix is unavailable.",
        )
    resolved_vehicle_class = resolve_vehicle_class(vehicle_class)
    return {
        "durations_seconds": result["durations"],
        "distances_meters": [
            [None if value is None else round(float(value) * 1000.0, 1) for value in row]
            for row in result["distances"]
        ],
        "durations_minutes": [
            [None if value is None else round(float(value) / 60.0, 1) for value in row]
            for row in result["durations"]
        ],
        "distances_km": result["distances"],
        "provider": f"VALHALLA_OSM_{resolved_vehicle_class.upper()}",
        "vehicle_class": resolved_vehicle_class,
        "attribution": result.get("attribution") or "© OpenStreetMap contributors",
    }




# =============================================================================
# PHASE 5 MAPBOX MODULAR ENDPOINTS
# =============================================================================

@router.get("/config")
async def get_map_config():
    """Returns Mapbox client configuration, public token, and map style vector URLs."""
    from backend.core.config import settings
    raw_token = (settings.MAPBOX_PUBLIC_TOKEN or "").strip()
    is_secret_misconfig = raw_token.lower().startswith("sk.")
    placeholder_fragments = ("placeholder", "changeme", "your_token", "your-token", "your_mapbox", "<mapbox", "example")
    is_valid_public = (
        not is_secret_misconfig
        and raw_token.startswith("pk.")
        and len(raw_token) >= 20
        and not any(ch.isspace() for ch in raw_token)
        and not any(frag in raw_token.lower() for frag in placeholder_fragments)
    )
    safe_public_token = raw_token if is_valid_public else ""
    return {
        "mapbox_public_token": safe_public_token,
        "token_configured": bool(safe_public_token),
        "token_valid_prefix": is_valid_public,
        "has_secret_token_misconfiguration": is_secret_misconfig,
        "osm_vector_tile_template": (
            (settings.OSM_VECTOR_TILE_TEMPLATE or "").strip()
            if (settings.OSM_VECTOR_TILE_TEMPLATE or "").strip().startswith("https://")
            and "{z}" in (settings.OSM_VECTOR_TILE_TEMPLATE or "")
            and "{x}" in (settings.OSM_VECTOR_TILE_TEMPLATE or "")
            and "{y}" in (settings.OSM_VECTOR_TILE_TEMPLATE or "")
            else ""
        ),
        "default_center": {"latitude": 28.6139, "longitude": 77.2090},
        "styles": {
            "streets": "mapbox://styles/mapbox/streets-v12",
            "dark": "mapbox://styles/mapbox/dark-v11",
            "satellite": "mapbox://styles/mapbox/satellite-streets-v12",
            "navigation_day": "mapbox://styles/mapbox/navigation-day-v1",
            "navigation_night": "mapbox://styles/mapbox/navigation-night-v1"
        }
    }


class MapSearchPayload(BaseModel):
    query: str = Field(min_length=1, max_length=256)
    proximity_lat: Optional[float] = Field(None, ge=-90, le=90)
    proximity_lng: Optional[float] = Field(None, ge=-180, le=180)
    session_token: Optional[str] = Field(None, max_length=128)
    place_type: Optional[str] = Field(None, max_length=32)
    limit: int = Field(20, ge=1, le=25)


class MapSuggestPayload(BaseModel):
    query: str = Field(min_length=1, max_length=256)
    session_token: Optional[str] = Field(None, max_length=128)
    proximity_lat: Optional[float] = Field(None, ge=-90, le=90)
    proximity_lng: Optional[float] = Field(None, ge=-180, le=180)
    place_type: Optional[str] = Field(None, max_length=32)
    limit: int = Field(20, ge=1, le=25)


class MapRetrievePayload(BaseModel):
    mapbox_id: str = Field(min_length=1, max_length=512)
    session_token: Optional[str] = Field(None, max_length=128)


class VerifiedPlaceUpsertPayload(BaseModel):
    id: Optional[str] = Field(None, max_length=36)
    name: str = Field(min_length=2, max_length=180)
    full_address: str = Field(min_length=2, max_length=500)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    place_type: str = Field("LANDMARK", max_length=32)
    category: Optional[str] = Field(None, max_length=64)
    pincode: Optional[str] = Field(None, max_length=10)
    city: Optional[str] = Field(None, max_length=100)
    district: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=100)
    aliases: Optional[List[str]] = None
    mapbox_id: Optional[str] = Field(None, max_length=128)
    is_verified: bool = True
    verified_trip_count: int = Field(0, ge=0)
    popularity_score: float = Field(1.0, ge=0.0)


@router.post("/search")
async def search_places_mapbox(payload: MapSearchPayload, db: AsyncSession = Depends(get_db)):
    """Blended Verified Places, Mapbox Geocoding v5, and configured OSM Photon search."""
    service = MapSearchService()
    prox = (
        (payload.proximity_lat, payload.proximity_lng)
        if payload.proximity_lat is not None and payload.proximity_lng is not None
        else None
    )
    results = await service.search_places(
        payload.query,
        proximity=prox,
        session_token=payload.session_token,
        place_type=payload.place_type,
        limit=payload.limit,
        db=db,
    )
    return {"results": results, "count": len(results)}


@router.post("/search/suggest")
async def suggest_places_mapbox(payload: MapSuggestPayload, db: AsyncSession = Depends(get_db)):
    """Verified Places, Mapbox Geocoding v5, and configured OSM Photon suggestion endpoint."""
    service = MapSearchService()
    prox = (
        (payload.proximity_lat, payload.proximity_lng)
        if payload.proximity_lat is not None and payload.proximity_lng is not None
        else None
    )
    results = await service.suggest_places(
        payload.query,
        session_token=payload.session_token,
        proximity=prox,
        place_type=payload.place_type,
        limit=payload.limit,
        db=db,
    )
    return {
        "results": results,
        "count": len(results),
        "session_token": payload.session_token,
    }


@router.post("/search/retrieve")
async def retrieve_place_mapbox(payload: MapRetrievePayload, db: AsyncSession = Depends(get_db)):
    """Resolves full coordinates and metadata for a Search Box suggestion or verified place."""
    service = MapSearchService()
    place = await service.retrieve_place(
        mapbox_id=payload.mapbox_id,
        session_token=payload.session_token,
        db=db,
    )
    if not place:
        raise HTTPException(status_code=404, detail="Place not found or could not be retrieved.")
    return {**place, "place": place}


@router.get("/admin/places")
async def admin_list_verified_places(
    q: Optional[str] = Query(None, max_length=180),
    place_type: Optional[str] = Query(None, max_length=32),
    city: Optional[str] = Query(None, max_length=100),
    is_verified: Optional[bool] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await list_verified_places(
        db,
        query=q,
        place_type=place_type,
        city=city,
        is_verified=is_verified,
        limit=limit,
        offset=offset,
    )


@router.post("/admin/places")
async def admin_upsert_verified_place(
    payload: VerifiedPlaceUpsertPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    place = await upsert_verified_place(db, payload.model_dump())
    return {"status": "SAVED", "place": place, **place}


@router.post("/admin/places/seed")
async def admin_seed_verified_places(
    force: bool = Query(False),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    res = await seed_baseline_places(db, force=force)
    return {"status": "SEEDED", **res}


@router.delete("/admin/places/{place_id}")
async def admin_delete_verified_place(
    place_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await delete_verified_place(db, place_id)


class MapRoutePreviewPayload(BaseModel):
    origin_lat: float = Field(ge=-90, le=90)
    origin_lng: float = Field(ge=-180, le=180)
    destination_lat: float = Field(ge=-90, le=90)
    destination_lng: float = Field(ge=-180, le=180)
    intermediate_stops: Optional[List[CoordinateItem]] = None
    vehicle_class: str = Field("E_RICKSHAW", min_length=1, max_length=32)


@router.post("/route-preview")
async def route_preview_mapbox(
    payload: MapRoutePreviewPayload,
    db: AsyncSession = Depends(get_db),
):
    """Calculates multi-stop Mapbox route preview with distance, ETA, polyline, and Pan-India serviceability summary."""
    from backend.application.services.mapbox_modular_services import MapRoutingService
    from backend.application.services.service_area_service import ServiceAreaService

    service = MapRoutingService()
    stops = [(s.latitude, s.longitude) for s in payload.intermediate_stops] if payload.intermediate_stops else None
    route_data = await service.calculate_route(
        origin=(payload.origin_lat, payload.origin_lng),
        destination=(payload.destination_lat, payload.destination_lng),
        intermediate_stops=stops,
        alternatives=True,
        allow_estimated_fallback=False,
        vehicle_class=payload.vehicle_class,
    )
    valid_road_providers = {
        "VALHALLA_OSM_CAR",
        "VALHALLA_OSM_TWO_WHEELER",
        "VALHALLA_OSM_E_RICKSHAW",
    }
    route_points = route_data.get("points", []) if isinstance(route_data, dict) else []
    from backend.application.services.vehicle_routing import resolve_vehicle_class
    resolved_vehicle_class = resolve_vehicle_class(payload.vehicle_class)
    if (
        not isinstance(route_data, dict)
        or not route_data.get("success")
        or route_data.get("provider") not in valid_road_providers
        or route_data.get("provider") != f"VALHALLA_OSM_{resolved_vehicle_class.upper()}"
        or not isinstance(route_points, list)
        or len(route_points) < 2
    ):
        raise HTTPException(
            status_code=503,
            detail="A verified road route is temporarily unavailable. No direct shortcut route was drawn.",
        )
    route_dist_km = float(route_data.get("distance_km") or 0.0)
    serviceability_info: Dict[str, Any]
    try:
        meta = await ServiceAreaService(db).evaluate_route_serviceability(
            pickup_lat=payload.origin_lat,
            pickup_lng=payload.origin_lng,
            destination_lat=payload.destination_lat,
            destination_lng=payload.destination_lng,
            actual_route_distance_km=route_dist_km if route_dist_km > 0 else None,
        )
        serviceability_info = {
            "eligible": True,
            "trip_scope": meta.trip_scope,
            "drop_off_only": meta.drop_off_only,
            "origin_service_area_id": meta.origin_zone.id,
            "origin_city_code": meta.origin_city_code,
            "destination_service_area_id": meta.destination_zone.id if meta.destination_zone else None,
            "destination_city_code": meta.destination_city_code,
            "corridor_id": meta.corridor_id,
            "max_trip_distance_km": meta.max_trip_distance_km,
            "reason": None,
        }
    except HTTPException as exc:
        serviceability_info = {
            "eligible": False,
            "trip_scope": None,
            "drop_off_only": False,
            "reason": str(exc.detail),
            "status_code": exc.status_code,
        }
    if isinstance(route_data, dict):
        return {
            **route_data,
            "vehicle_class": resolved_vehicle_class,
            "serviceability": serviceability_info,
            "attribution": route_data.get("attribution") or "© Mapbox",
        }
    return route_data


class DriverTelemetryPayload(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    heading: Optional[float] = None
    speed_kmh: Optional[float] = None
    accuracy_meters: Optional[float] = None
    ride_id: Optional[str] = None
    source: str = "GPS"


@router.post("/driver-telemetry")
async def ingest_driver_telemetry(
    payload: DriverTelemetryPayload,
    current_user: User = Depends(get_current_driver),
    db: AsyncSession = Depends(get_db)
):
    """
    Ingests live driver location from Driver Android app, verifies spoofing,
    evaluates geofences, and appends to ride_location_history if in active ride.
    """
    from sqlalchemy import select
    from backend.application.services.mapbox_modular_services import (
        DriverLocationService, LiveRideTrackingService, GeofenceService, RouteDeviationService
    )

    stmt = select(DriverProfile).where(DriverProfile.user_id == current_user.id)
    res = await db.execute(stmt)
    driver = res.scalar_one_or_none()
    if not driver:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Driver profile not found.")
    driver_id = driver.id

    if payload.ride_id:
        ride = await db.get(Ride, payload.ride_id)
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")
        if ride.assigned_driver_id != driver_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: You are not the assigned driver for this ride.",
            )

    loc = await DriverLocationService.record_driver_location(
        db=db,
        driver_id=driver_id,
        latitude=payload.latitude,
        longitude=payload.longitude,
        heading=payload.heading,
        speed_kmh=payload.speed_kmh,
        accuracy_meters=payload.accuracy_meters,
        source=payload.source
    )

    geofence_events = await GeofenceService.evaluate_geofences(
        db=db,
        driver_id=driver_id,
        latitude=payload.latitude,
        longitude=payload.longitude,
        ride_id=payload.ride_id
    )

    deviation_alert = None
    if payload.ride_id:
        await LiveRideTrackingService.record_ride_breadcrumb(
            db=db,
            ride_id=payload.ride_id,
            driver_id=driver_id,
            latitude=payload.latitude,
            longitude=payload.longitude,
            heading=payload.heading,
            speed_kmh=payload.speed_kmh,
            accuracy_meters=payload.accuracy_meters
        )
        dev = await RouteDeviationService.check_route_deviation(
            db=db,
            ride_id=payload.ride_id,
            driver_id=driver_id,
            current_lat=payload.latitude,
            current_lng=payload.longitude
        )
        if dev:
            deviation_alert = {
                "deviation_meters": dev.deviation_meters,
                "severity": dev.severity
            }

        # Broadcast live telemetry update to connected Customer / Admin WebSockets
        try:
            from datetime import datetime, timezone
            from backend.api.routes.ws import ws_manager
            recorded_at = datetime.now(timezone.utc).isoformat()
            event_payload = {
                "event_type": "DRIVER_LOCATION_UPDATE",
                "ride_id": payload.ride_id,
                "driver_id": driver_id,
                "timestamp": recorded_at,
                "payload": {
                    "latitude": payload.latitude,
                    "longitude": payload.longitude,
                    "heading": payload.heading,
                    "speed_mps": payload.speed_kmh / 3.6 if payload.speed_kmh is not None else None,
                    "accuracy_m": payload.accuracy_meters,
                    "timestamp": recorded_at,
                },
            }
            if deviation_alert:
                event_payload["payload"]["deviation_alert"] = deviation_alert
            await ws_manager.broadcast_ride_update(payload.ride_id, event_payload)
        except Exception:
            pass

    return {
        "status": "RECORDED",
        "location_id": loc.id,
        "spoof_risk_score": loc.spoof_risk_score,
        "geofence_events": geofence_events,
        "deviation_alert": deviation_alert
    }


@router.get("/live-ride/{ride_id}")
async def get_live_ride_map(
    ride_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Authoritative live ride tracking endpoint returning driver position,
    remaining distance, ETA, route polyline, and stale location detector.
    """
    await _ensure_ride_telemetry_access(db, ride_id, current_user)
    from backend.application.services.mapbox_modular_services import LiveRideTrackingService
    telemetry = await LiveRideTrackingService.get_latest_ride_telemetry(db, ride_id)
    if not telemetry:
        raise HTTPException(status_code=404, detail="Active ride telemetry not found")
    return telemetry


@router.get("/trip-history/{ride_id}")
async def get_trip_history_breadcrumbs(
    ride_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Returns historical breadcrumb sequence for completed trip playback."""
    ride = await _ensure_ride_telemetry_access(db, ride_id, current_user)
    from backend.application.services.mapbox_modular_services import TripHistoryService
    import logging
    _log = logging.getLogger("backend.routes.location")
    try:
        crumbs = await TripHistoryService.get_trip_breadcrumbs(db, ride_id)
    except Exception:
        crumbs = []

    if crumbs:
        last_distance = crumbs[-1].get("distance_km", 0.0)
        return {
            "ride_id": ride_id,
            "breadcrumbs": crumbs,
            "count": len(crumbs),
            "is_synthetic": False,
            "source": "database_records",
            "summary": {
                "origin": getattr(ride, "pickup_address", None) or "Pickup Point",
                "destination": getattr(ride, "destination_address", None) or "Destination Point",
                "distance_km": last_distance if last_distance > 0 else float(getattr(ride, "estimated_distance_km", 0.0) or 0.0),
                "data_type": "Persisted GPS Breadcrumbs",
                "started_at": crumbs[0].get("recorded_at"),
                "ended_at": crumbs[-1].get("recorded_at")
            }
        }

    # If no breadcrumbs are recorded in DB, return empty real payload
    return {
        "ride_id": ride_id,
        "breadcrumbs": [],
        "count": 0,
        "is_synthetic": False,
        "source": "database_records",
        "summary": None
    }


@router.get("/admin/fleet-map")
async def get_admin_fleet_map(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    """Admin live fleet radar returning real-time pilot locations and status."""
    from sqlalchemy import select, desc, and_
    from backend.domain.models import DriverProfile, DriverAvailability, DriverLocation, User, DriverVehicleAssignment, Vehicle

    fleet = {}
    now = datetime.now(timezone.utc)
    try:
        stmt = (
            select(DriverProfile, DriverAvailability, DriverLocation, User, Vehicle)
            .outerjoin(User, User.id == DriverProfile.user_id)
            .outerjoin(DriverAvailability, DriverAvailability.driver_id == DriverProfile.id)
            .outerjoin(DriverLocation, DriverLocation.driver_id == DriverProfile.id)
            .outerjoin(
                DriverVehicleAssignment,
                and_(
                    DriverVehicleAssignment.driver_id == DriverProfile.id,
                    DriverVehicleAssignment.is_active.is_(True),
                ),
            )
            .outerjoin(Vehicle, Vehicle.id == DriverVehicleAssignment.vehicle_id)
            .order_by(desc(DriverLocation.recorded_at))
        )
        res = await db.execute(stmt)
        rows = res.all()

        for prof, avail, loc, user, vehicle in rows:
            if prof.id not in fleet and loc:
                is_online = bool(avail.is_online) if avail else False
                is_busy = bool(avail.is_busy) if avail else False

                # Check location freshness (stale if > 15 minutes or driver offline)
                rec_at = loc.recorded_at if loc.recorded_at.tzinfo else loc.recorded_at.replace(tzinfo=timezone.utc)
                age_seconds = max(0, int((now - rec_at).total_seconds()))
                is_stale = age_seconds > 900 or not is_online

                if not is_online:
                    mapped_status = "offline"
                elif is_busy:
                    mapped_status = "on_trip"
                else:
                    mapped_status = "available"

                driver_name = (user.full_name if user and user.full_name else None) or prof.security_badge_id or "Pilot"
                vehicle_model = " ".join(part for part in (vehicle.make, vehicle.model) if part) if vehicle else None
                fleet[prof.id] = {
                    "id": prof.id,
                    "driver": driver_name,
                    "plate": vehicle.license_plate if vehicle else None,
                    "model": vehicle_model,
                    "lat": loc.latitude,
                    "lng": loc.longitude,
                    "speed": loc.speed if loc.speed is not None else None,
                    "heading": loc.heading if loc.heading is not None else 0.0,
                    "battery": None,
                    "status": mapped_status,
                    "is_online": is_online,
                    "is_stale": is_stale,
                    "freshness_seconds": age_seconds,
                    "last_seen": rec_at.isoformat(),
                    "is_synthetic": False
                }
    except Exception as exc:
        logger.warning(f"Error fetching real-time fleet locations: {exc}", exc_info=True)
        fleet = {}

    if fleet:
        fleet_list = list(fleet.values())
        return {
            "fleet": fleet_list,
            "drivers": fleet_list,
            "count": len(fleet_list),
            "is_live": True,
            "source": "database_live"
        }

    return {
        "fleet": [],
        "drivers": [],
        "count": 0,
        "is_live": True,
        "source": "database_live"
    }


class GeofencePolygonPayload(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    zone_type: str = Field("Operational Zone")
    city_code: Optional[str] = Field(None, min_length=2, max_length=16)
    color: Optional[str] = "#d4af37"
    surge_multiplier: Optional[float] = 1.0
    coordinates: Any  # legacy [longitude, latitude] ring or GeoJSON Polygon / MultiPolygon


@router.get("/geofences")
async def list_geofences_location(db: AsyncSession = Depends(get_db)):
    """Returns persisted active operational, surge, and restricted geofences from the database."""
    from sqlalchemy import select
    from backend.domain.models import GeofenceZone
    import json

    rows = (
        await db.execute(
            select(GeofenceZone).where(GeofenceZone.is_active.is_(True)).order_by(GeofenceZone.created_at.desc())
        )
    ).scalars().all()
    from backend.application.services.geofence_geometry import (
        geometry_to_geojson,
        validate_boundary_input,
    )

    geofences = []
    for z in rows:
        try:
            raw = json.loads(z.coordinates_json or "[]")
            normalized, geometry = validate_boundary_input(raw)
            geometry_json = geometry_to_geojson(geometry)
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            normalized = []
            geometry_json = None
            if z.is_active:
                raise HTTPException(
                    status_code=503,
                    detail=f"Active geofence '{z.name}' has invalid polygon data; location listing is blocked.",
                )
        geofences.append({
            "id": z.id,
            "name": z.name,
            "zone_type": z.zone_type,
            "city_code": z.city_code,
            "surge_multiplier": z.surge_multiplier,
            "is_active": z.is_active,
            "coordinates": normalized,
            "geometry": geometry_json,
            "geometry_type": geometry_json.get("type") if geometry_json else None,
            "created_at": z.created_at.isoformat() if z.created_at else None,
        })
    return {"geofences": geofences, "count": len(geofences)}


@router.post("/geofences")
async def create_geofence_location(
    payload: GeofencePolygonPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    """Creates and persists a new polygon geofence zone for surge or operational tracking."""
    from backend.application.services.admin_advanced_service import AdminAdvancedService

    from backend.application.services.geofence_geometry import validate_boundary_input, geometry_to_geojson

    city_code = (payload.city_code or "").strip().upper()
    if not city_code:
        raise HTTPException(status_code=400, detail="city_code is required for geofence creation.")
    try:
        normalized_geometry, parsed_geometry = validate_boundary_input(payload.coordinates)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if payload.zone_type.strip().upper() == "SERVICE_AREA":
        # This legacy route must never create an immediately-active service
        # area. Route SERVICE_AREA through the same audited DRAFT lifecycle.
        from backend.application.services.admin_governance_service import AdminGovernanceService
        result = await AdminGovernanceService(db).save_geofence(
            admin.id,
            None,
            {
                "name": payload.name.strip(),
                "zone_type": "SERVICE_AREA",
                "city_code": city_code,
                "coordinates": normalized_geometry,
                "surge_multiplier": float(payload.surge_multiplier or 1.0),
                "is_active": False,
            },
        )
        return {
            "status": "DRAFT",
            "id": result["id"],
            "name": result["name"],
            "zone_type": result["zone_type"],
            "city_code": result["city_code"],
            "color": payload.color,
            "surge_multiplier": result["surge_multiplier"] if "surge_multiplier" in result else float(payload.surge_multiplier or 1.0),
            "coordinates": normalized_geometry,
            "geometry": geometry_to_geojson(parsed_geometry),
        }

    zone = await AdminAdvancedService.create_geofence(
        session=db,
        name=payload.name.strip(),
        zone_type=payload.zone_type.strip(),
        coordinates=normalized_geometry,
        surge_multiplier=float(payload.surge_multiplier or 1.0),
        city_code=city_code,
    )
    await db.commit()
    await db.refresh(zone)
    return {
        "status": "CREATED",
        "id": zone.id,
        "name": zone.name,
        "zone_type": zone.zone_type,
        "city_code": zone.city_code,
        "color": payload.color,
        "surge_multiplier": zone.surge_multiplier,
        "coordinates": normalized_geometry,
        "geometry": geometry_to_geojson(parsed_geometry),
        "created_at": zone.created_at.isoformat() if zone.created_at else datetime.now(timezone.utc).isoformat()
    }


class EmergencyPingPayload(BaseModel):
    alert_id: Optional[str] = None
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    ride_id: Optional[str] = None
    speed_kmh: Optional[float] = None
    accuracy_meters: Optional[float] = None
    battery_level: Optional[float] = None


@router.post("/emergency-ping")
async def record_emergency_ping(
    payload: EmergencyPingPayload,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Ingests critical GPS telemetry during an active SOS emergency event."""
    from backend.application.services.mapbox_modular_services import EmergencyLocationService

    resolved_alert_id = (payload.alert_id or "").strip() or None
    resolved_ride_id = (payload.ride_id or "").strip() or None

    if not resolved_alert_id:
        stmt = select(EmergencyAlert).where(EmergencyAlert.status.in_(["ACTIVE", "DISPATCHED"]))
        if resolved_ride_id:
            stmt = stmt.where(EmergencyAlert.ride_id == resolved_ride_id)
        else:
            stmt = stmt.where(EmergencyAlert.triggered_by_user_id == current_user.id)
        stmt = stmt.order_by(EmergencyAlert.created_at.desc()).limit(1)
        active_alert = (await db.execute(stmt)).scalar_one_or_none()
        if not active_alert and resolved_ride_id:
            active_alert = (
                await db.execute(
                    select(EmergencyAlert)
                    .where(
                        EmergencyAlert.triggered_by_user_id == current_user.id,
                        EmergencyAlert.status.in_(["ACTIVE", "DISPATCHED"]),
                    )
                    .order_by(EmergencyAlert.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        if not active_alert:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No active emergency alert found for this user or ride.",
            )
        resolved_alert_id = active_alert.id
        if not resolved_ride_id:
            resolved_ride_id = active_alert.ride_id

    ev = await EmergencyLocationService.record_emergency_ping(
        db=db,
        alert_id=resolved_alert_id,
        user_id=current_user.id,
        latitude=payload.latitude,
        longitude=payload.longitude,
        ride_id=resolved_ride_id,
        speed_kmh=payload.speed_kmh,
        accuracy_meters=payload.accuracy_meters,
        battery_level=payload.battery_level
    )
    return {
        "status": "EMERGENCY_PING_RECORDED",
        "event_id": ev.id,
        "alert_id": resolved_alert_id,
        "ride_id": resolved_ride_id,
    }
