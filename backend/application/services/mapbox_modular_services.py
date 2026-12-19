"""
Modular Mapbox Application Services for RideGo.
Implements:
- MapSearchService: Forward/reverse geocoding, search suggestions, caching.
- MapRoutingService: Directions, polylines, multi-stops, route preview.
- DriverLocationService: Ingests telemetry, updates driver_locations, validates heading/speed.
- LiveRideTrackingService: Appends to ride_location_history, broadcasts live driver telemetry to ride subscribers.
- GeofenceService: CRUD, point-in-polygon checks, geofence event logging.
- DriverDispatchService: Nearest driver search with matrix or haversine ranking.
- RouteDeviationService: Calculates distance from route polyline, triggers route_deviation_events.
- TripHistoryService: Queries ride routes and location history.
- EmergencyLocationService: Records high-priority SOS telemetry to emergency_location_events.
"""
import asyncio
import hashlib
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services.road_eta_service import road_eta_service
from backend.application.services.geofence_geometry import parse_stored_geometry, point_is_inside
from backend.domain.models import (
    DriverAvailability, DriverLocation, DriverProfile, EmergencyLocationEvent,
    GeofenceEvent, GeofenceZone, LocationSharingSession, MapApiUsageLog,
    Ride, RideLocationHistory, RideRoute, RideStop, RouteDeviationEvent,
    VerifiedPlace,
)
from backend.infrastructure.cache.redis_client import redis_client
from backend.integrations.maps.mapbox_service import MapboxService

logger = logging.getLogger("backend.services.mapbox")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def point_in_polygon(lat: float, lng: float, polygon) -> bool:
    """Test legacy (lat,lng) rings or validated Polygon/MultiPolygon geometry."""
    if hasattr(polygon, "covers"):
        return point_is_inside(lat, lng, polygon)
    if not isinstance(polygon, (list, tuple)) or len(polygon) < 3:
        return False
    inside = False
    j = len(polygon) - 1
    for i in range(len(polygon)):
        yi, xi = polygon[i]
        yj, xj = polygon[j]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


CONSISTENT_PLACE_FIELDS = (
    "id",
    "mapbox_id",
    "name",
    "full_address",
    "latitude",
    "longitude",
    "category",
    "place_type",
    "pincode",
    "city",
    "district",
    "state",
    "provider",
    "is_verified",
    "requires_retrieve",
    "distance_km",
    "aliases",
)


def _normalize_place_item(
    raw: Dict[str, Any],
    proximity: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    lat = raw.get("latitude")
    lng = raw.get("longitude")
    dist_km = raw.get("distance_km")
    if (
        dist_km is None
        and lat is not None
        and lng is not None
        and proximity is not None
        and proximity[0] is not None
        and proximity[1] is not None
    ):
        dist_km = round(haversine_km(float(proximity[0]), float(proximity[1]), float(lat), float(lng)), 2)

    item_id = raw.get("id") or raw.get("mapbox_id") or raw.get("place_id") or ""
    mapbox_id = raw.get("mapbox_id") or item_id
    return {
        "id": str(item_id),
        "mapbox_id": str(mapbox_id),
        "name": raw.get("name") or "",
        "full_address": raw.get("full_address") or raw.get("address") or raw.get("name") or "",
        "latitude": round(float(lat), 6) if lat is not None else None,
        "longitude": round(float(lng), 6) if lng is not None else None,
        "category": raw.get("category"),
        "place_type": raw.get("place_type") or "LANDMARK",
        "pincode": raw.get("pincode"),
        "city": raw.get("city"),
        "district": raw.get("district"),
        "state": raw.get("state"),
        "provider": raw.get("provider") or raw.get("provider_mode") or "UNKNOWN",
        "is_verified": bool(raw.get("is_verified", False)),
        "requires_retrieve": bool(raw.get("requires_retrieve", lat is None or lng is None)),
        "distance_km": dist_km,
        "aliases": raw.get("aliases") if isinstance(raw.get("aliases"), list) else [],
    }


def _deduplicate_places(items: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    from backend.application.services.verified_places_service import normalize_place_text

    seen_ids: set[str] = set()
    seen_spatial: set[Tuple[str, Any, Any]] = set()
    seen_name_area: set[Tuple[str, str]] = set()
    deduped: List[Dict[str, Any]] = []

    for item in items:
        mid = (item.get("mapbox_id") or item.get("id") or "").strip()
        if mid and mid in seen_ids:
            continue

        norm_name = normalize_place_text(item.get("name"))
        norm_city = normalize_place_text(item.get("city"))
        norm_pin = str(item.get("pincode") or "").strip()
        lat = item.get("latitude")
        lng = item.get("longitude")

        area_keys: List[Tuple[str, str]] = []
        if norm_name:
            if norm_city:
                area_keys.append((norm_name, f"city:{norm_city}"))
            if norm_pin:
                area_keys.append((norm_name, f"pin:{norm_pin}"))

        if lat is not None and lng is not None:
            spatial_key: Optional[Tuple[str, Any, Any]] = (norm_name, round(float(lat), 5), round(float(lng), 5))
            if norm_name and spatial_key in seen_spatial:
                continue
        else:
            spatial_key = None
            if norm_name and any(ak in seen_name_area for ak in area_keys):
                continue

        if mid:
            seen_ids.add(mid)
        if norm_name and spatial_key is not None:
            seen_spatial.add(spatial_key)
        for ak in area_keys:
            seen_name_area.add(ak)
        deduped.append(item)
        if len(deduped) >= limit:
            break

    return deduped


class MapSearchService:
    def __init__(self, mapbox: Optional[MapboxService] = None):
        self.mapbox = mapbox or MapboxService()

    async def _get_cache_version(self) -> str:
        from backend.application.services.verified_places_service import VERIFIED_PLACES_CACHE_VERSION_KEY

        try:
            ver = await redis_client.get(VERIFIED_PLACES_CACHE_VERSION_KEY)
            return ver or "0"
        except Exception:
            return "0"

    @staticmethod
    def _text_relevance(item: Dict[str, Any], query: str) -> int:
        from backend.application.services.verified_places_service import (
            expand_place_query_variants,
            normalize_place_text,
        )

        q = normalize_place_text(query)
        query_variants = expand_place_query_variants(query)
        if not q:
            return 0
        name = normalize_place_text(item.get("name"))
        address = normalize_place_text(item.get("full_address"))
        aliases = [
            normalize_place_text(alias)
            for alias in (item.get("aliases") or [])
            if isinstance(alias, str)
        ]
        candidates = [name, *aliases]
        if any(variant in candidates for variant in query_variants):
            return 1000 if q in candidates else 920
        if any(
            candidate.startswith(variant)
            for candidate in candidates if candidate
            for variant in query_variants
        ):
            return 850
        if any(
            variant in candidate
            for candidate in candidates if candidate
            for variant in query_variants
        ):
            return 700
        if address == q:
            return 650
        if q and address.startswith(q):
            return 575
        if q and q in address:
            return 450
        query_tokens = [token for token in q.split() if len(token) >= 2]
        haystack = " ".join([name, address, *aliases])
        if query_tokens:
            matched = sum(1 for token in query_tokens if token in haystack)
            if matched == len(query_tokens):
                return 350 + matched
            if matched:
                return 200 + matched
        return 0

    @classmethod
    def _rank_places(
        cls,
        items: List[Dict[str, Any]],
        query: str,
        limit: int,
        proximity: Optional[Tuple[float, float]],
    ) -> List[Dict[str, Any]]:
        deduped = _deduplicate_places(items, limit=max(limit * 4, limit))
        scored = []
        for item in deduped:
            relevance = cls._text_relevance(item, query)
            # Keep provider results only when the typed words actually match.
            if relevance <= 0:
                continue
            distance = item.get("distance_km")
            try:
                distance_value = float(distance) if distance is not None else 1e9
            except (TypeError, ValueError):
                distance_value = 1e9
            verified_boost = 1 if item.get("is_verified") else 0
            scored.append(((-relevance, distance_value, -verified_boost), item))
        scored.sort(key=lambda row: row[0])
        ranked = [item for _, item in scored[:limit]]
        for item in ranked:
            item.setdefault("aliases", [])
        return ranked

    async def _blended_search(
        self,
        query: str,
        proximity: Optional[Tuple[float, float]] = None,
        session_token: Optional[str] = None,
        place_type: Optional[str] = None,
        limit: int = 20,
        db: Optional[AsyncSession] = None,
        mode: str = "search",
    ) -> List[Dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return []
        from backend.application.services.verified_places_service import expand_place_query_variants
        query_variants = expand_place_query_variants(q)

        # Keep payloads bounded; UI can request up to 25 suggestions.
        limit = max(1, min(int(limit), 25))
        has_prox = proximity is not None and proximity[0] is not None and proximity[1] is not None
        prox = (float(proximity[0]), float(proximity[1])) if has_prox else None
        prox_key = f"{round(prox[0], 3)}_{round(prox[1], 3)}" if prox is not None else "none"
        ver = await self._get_cache_version()
        q_hash = hashlib.sha256(
            f"{mode}|{q.casefold()}|{prox_key}|{(place_type or '').upper()}|{limit}|{db is not None}|{ver}".encode("utf-8")
        ).hexdigest()[:24]
        cache_key = f"places:blended:{mode}:{q_hash}"

        cached = await redis_client.get_json(cache_key)
        if isinstance(cached, list):
            return cached

        collected: List[Dict[str, Any]] = []

        # 1. Curated/verified Indian places. Do not let their count prevent other
        # providers from contributing nearby shops, roads, and small localities.
        if db is not None:
            try:
                from backend.application.services.verified_places_service import search_verified_places

                verified_rows = await search_verified_places(
                    db,
                    q,
                    proximity=prox,
                    place_type=place_type,
                    limit=min(limit * 2, 50),
                )
                collected.extend(_normalize_place_item(row, prox) for row in verified_rows)
            except Exception as exc:
                logger.warning("Verified places search error: %s", exc)

        # 2. India-wide Mapbox Geocoding v5. Mapbox Search Box is not used for
        # Indian autocomplete because India is not in its documented supported geography.
        try:
            geocoded = await self.mapbox.geocode_forward(
                q,
                proximity=prox,
                country="IN",
                language="en",
                limit=min(limit, 10),
                db=db,
            )
            collected.extend(_normalize_place_item(item, prox) for item in geocoded)
        except Exception as exc:
            logger.warning("Mapbox forward geocoding failed: %s", exc)

        # 3. Optional self-hosted Photon instance backed by OpenStreetMap.
        # Public demo endpoints are deliberately not hard-coded for commercial use.
        from backend.core.config import settings
        if settings.OSM_PHOTON_API_URL:
            try:
                # Run a bounded set of local spelling variants against the local
                # Photon instance. Mapbox is queried once to avoid multiplying
                # paid requests for every autocomplete keystroke.
                photon_queries = query_variants[:4] or [q]
                batches = await asyncio.gather(
                    *(
                        self.mapbox.fallback_open_geocode(
                            variant,
                            proximity=prox,
                            limit=min(limit, 20),
                        )
                        for variant in photon_queries
                    ),
                    return_exceptions=True,
                )
                for batch in batches:
                    if isinstance(batch, Exception):
                        logger.warning("Configured OSM Photon search failed: %s", batch)
                        continue
                    collected.extend(_normalize_place_item(item, prox) for item in batch)
            except Exception as exc:
                logger.warning("Configured OSM Photon search failed: %s", exc)

        if place_type and place_type.strip():
            target_type = place_type.strip().upper()
            filtered = [c for c in collected if (c.get("place_type") or "").upper() == target_type]
            collected = filtered

        results = self._rank_places(collected, q, limit=limit, proximity=prox)
        if results:
            await redis_client.set_json(cache_key, results, ex=60)
        return results

    async def suggest_places(
        self,
        query: str,
        session_token: Optional[str] = None,
        proximity: Optional[Tuple[float, float]] = None,
        place_type: Optional[str] = None,
        limit: int = 20,
        db: Optional[AsyncSession] = None,
    ) -> List[Dict[str, Any]]:
        return await self._blended_search(
            query=query,
            proximity=proximity,
            session_token=session_token,
            place_type=place_type,
            limit=limit,
            db=db,
            mode="suggest",
        )

    async def retrieve_place(
        self,
        mapbox_id: str,
        session_token: Optional[str] = None,
        db: Optional[AsyncSession] = None,
    ) -> Optional[Dict[str, Any]]:
        mid = (mapbox_id or "").strip()
        if not mid:
            return None

        # 1. Check Verified Places DB first
        if db is not None:
            try:
                row = (
                    await db.execute(
                        select(VerifiedPlace).where(
                            or_(VerifiedPlace.id == mid, VerifiedPlace.mapbox_id == mid)
                        )
                    )
                ).scalar_one_or_none()
                if row:
                    from backend.application.services.verified_places_service import serialize_verified_place

                    return _normalize_place_item(serialize_verified_place(row))
            except Exception as exc:
                logger.warning(f"VerifiedPlace lookup error during retrieve: {exc}")

        # 2. Check cached Search Box retrieve result
        cached = await redis_client.get_json(f"places:sb:retrieve:{mid}")
        if isinstance(cached, dict):
            return _normalize_place_item(cached)

        # 3. Call Mapbox Search Box API v1 `/retrieve`
        if session_token:
            retrieved = await self.mapbox.search_box_retrieve(mid, session_token=session_token, db=db)
            if retrieved:
                return _normalize_place_item(retrieved)

        return None

    async def search_places(
        self,
        query: str,
        proximity: Optional[Tuple[float, float]] = None,
        session_token: Optional[str] = None,
        place_type: Optional[str] = None,
        limit: int = 20,
        db: Optional[AsyncSession] = None,
    ) -> List[Dict[str, Any]]:
        return await self._blended_search(
            query=query,
            proximity=proximity,
            session_token=session_token,
            place_type=place_type,
            limit=limit,
            db=db,
            mode="search",
        )

    async def reverse_geocode(self, latitude: float, longitude: float) -> str:
        return await self.mapbox.geocode_reverse(latitude, longitude)


class MapRoutingService:
    def __init__(self, mapbox: Optional[MapboxService] = None):
        self.mapbox = mapbox or MapboxService()

    async def calculate_route(
        self,
        origin: Tuple[float, float],
        destination: Tuple[float, float],
        intermediate_stops: Optional[List[Tuple[float, float]]] = None,
        *,
        alternatives: bool = False,
        allow_estimated_fallback: bool = True,
        vehicle_class: str = "car",
    ) -> Dict[str, Any]:
        from backend.application.services.vehicle_routing import resolve_vehicle_class
        from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

        coords = [origin]
        if intermediate_stops:
            coords.extend(intermediate_stops)
        coords.append(destination)
        resolved_vehicle = resolve_vehicle_class(vehicle_class)

        # Vehicle-aware road restrictions are only guaranteed by the configured
        # OSM/Valhalla graph. Never substitute a generic car router when that graph
        # is absent or unavailable, including for car-width and clearance checks.
        osm_router = ValhallaRoutingService()
        return await osm_router.get_directions(
            coords,
            vehicle_class=resolved_vehicle,
            alternatives=alternatives,
        )


    async def save_ride_route(
        self,
        db: AsyncSession,
        ride_id: str,
        route_data: Dict[str, Any]
    ) -> RideRoute:
        from backend.application.services.vehicle_routing import add_route_profile_marker

        ride_route = RideRoute(
            ride_id=ride_id,
            polyline=route_data.get("polyline", ""),
            waypoints_json=json.dumps(route_data.get("points", [])),
            steps_json=json.dumps(
                route_data.get("steps") if isinstance(route_data.get("steps"), list) else [],
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            distance_km=float(route_data.get("distance_km", 0.0)),
            duration_minutes=float(route_data.get("duration_minutes", 0.0)),
            traffic_aware=route_data.get("provider") == "MAPBOX_DIRECTIONS_API",
            route_label=add_route_profile_marker(
                str(route_data.get("provider") or ""),
                route_data.get("route_label") or "Verified vehicle-access route",
            ),
        )
        db.add(ride_route)
        await db.commit()
        await db.refresh(ride_route)
        return ride_route


class DriverLocationService:
    @staticmethod
    async def record_driver_location(
        db: AsyncSession,
        driver_id: str,
        latitude: float,
        longitude: float,
        heading: Optional[float] = None,
        speed_kmh: Optional[float] = None,
        accuracy_meters: Optional[float] = None,
        source: str = "GPS"
    ) -> DriverLocation:
        # Check spoof risk (teleportation > 150 km/h)
        stmt = select(DriverLocation).where(DriverLocation.driver_id == driver_id).order_by(desc(DriverLocation.recorded_at)).limit(1)
        res = await db.execute(stmt)
        last_loc = res.scalar_one_or_none()

        spoof_score = 0.0
        now = datetime.now(timezone.utc)
        if last_loc:
            # SQLite test databases may return a naive datetime even though the
            # column is timezone-aware. DriverLocation timestamps are written
            # in UTC, so interpret naive values as UTC before comparing them.
            last_recorded_at = last_loc.recorded_at
            if last_recorded_at.tzinfo is None:
                last_recorded_at = last_recorded_at.replace(tzinfo=timezone.utc)
            else:
                last_recorded_at = last_recorded_at.astimezone(timezone.utc)

            dt = (now - last_recorded_at).total_seconds()
            if dt > 0:
                dist_km = haversine_km(last_loc.latitude, last_loc.longitude, latitude, longitude)
                calculated_speed = (dist_km / (dt / 3600.0))
                if calculated_speed > 160.0:
                    spoof_score = 0.95  # Unlikely jump
                elif calculated_speed > 90.0:
                    spoof_score = 0.50

        location_entry = DriverLocation(
            driver_id=driver_id,
            latitude=latitude,
            longitude=longitude,
            heading=heading,
            speed=speed_kmh,
            accuracy=accuracy_meters,
            spoof_risk_score=spoof_score,
            source=source,
            recorded_at=now
        )
        db.add(location_entry)
        await db.commit()
        await db.refresh(location_entry)
        return location_entry


class LiveRideTrackingService:
    @staticmethod
    async def record_ride_breadcrumb(
        db: AsyncSession,
        ride_id: str,
        driver_id: str,
        latitude: float,
        longitude: float,
        heading: Optional[float] = None,
        speed_kmh: Optional[float] = None,
        accuracy_meters: Optional[float] = None
    ) -> RideLocationHistory:
        breadcrumb = RideLocationHistory(
            ride_id=ride_id,
            driver_id=driver_id,
            latitude=latitude,
            longitude=longitude,
            heading=heading,
            speed_kmh=speed_kmh,
            accuracy_meters=accuracy_meters,
            recorded_at=datetime.now(timezone.utc)
        )
        db.add(breadcrumb)
        await db.commit()
        await db.refresh(breadcrumb)
        return breadcrumb

    @staticmethod
    async def get_latest_ride_telemetry(db: AsyncSession, ride_id: str) -> Optional[Dict[str, Any]]:
        # Fetch active ride
        ride_stmt = select(Ride).where(Ride.id == ride_id)
        ride_res = await db.execute(ride_stmt)
        ride = ride_res.scalar_one_or_none()
        if not ride:
            return None

        # Fetch latest driver location
        latest_loc = None
        if ride.assigned_driver_id:
            loc_stmt = select(DriverLocation).where(DriverLocation.driver_id == ride.assigned_driver_id).order_by(desc(DriverLocation.recorded_at)).limit(1)
            loc_res = await db.execute(loc_stmt)
            latest_loc = loc_res.scalar_one_or_none()

        # Fetch saved route
        route_stmt = select(RideRoute).where(RideRoute.ride_id == ride_id).order_by(desc(RideRoute.created_at)).limit(1)
        route_res = await db.execute(route_stmt)
        saved_route = route_res.scalar_one_or_none()

        driver_lat = latest_loc.latitude if latest_loc else ride.pickup_latitude
        driver_lng = latest_loc.longitude if latest_loc else ride.pickup_longitude

        # Compute remaining distance & ETA to target (pickup or dropoff depending on ride status)
        target_lat = ride.destination_latitude if ride.status == "IN_PROGRESS" else ride.pickup_latitude
        target_lng = ride.destination_longitude if ride.status == "IN_PROGRESS" else ride.pickup_longitude
        vehicle_class = "unknown"
        eta_info: Dict[str, Any] = {}

        try:
            from backend.application.services.vehicle_routing import resolve_vehicle_class_for_category
            vehicle_class = await resolve_vehicle_class_for_category(
                db, ride.vehicle_category_id
            )
            eta_info = await road_eta_service.compute_pickup_eta(
                driver_lat=driver_lat,
                driver_lng=driver_lng,
                pickup_lat=target_lat,
                pickup_lng=target_lng,
                vehicle_class=vehicle_class,
            )
            remaining_dist_km = float(
                eta_info.get("distance_km", haversine_km(driver_lat, driver_lng, target_lat, target_lng))
            )
            eta_minutes = max(1, int(round(float(eta_info.get("duration_minutes", 1.0)))))
            eta_provider = eta_info.get("provider", "ROAD_ETA_SERVICE")
        except Exception:
            remaining_dist_km = haversine_km(driver_lat, driver_lng, target_lat, target_lng)
            eta_minutes = max(1, int(round((remaining_dist_km / 22.0) * 60.0)))
            eta_provider = "HAVERSINE_FALLBACK"
            eta_info = {"is_road_network_routed": False, "is_approximate_fallback": True}

        is_stale = False
        last_updated_dt = datetime.now(timezone.utc)
        if latest_loc and latest_loc.recorded_at is not None:
            rec_at = latest_loc.recorded_at
            if rec_at.tzinfo is None:
                rec_at = rec_at.replace(tzinfo=timezone.utc)
            else:
                rec_at = rec_at.astimezone(timezone.utc)
            last_updated_dt = rec_at
            age_sec = (datetime.now(timezone.utc) - rec_at).total_seconds()
            is_stale = age_sec > 45.0

        return {
            "ride_id": ride_id,
            "status": ride.status,
            "driver_id": ride.assigned_driver_id,
            "driver_latitude": driver_lat,
            "driver_longitude": driver_lng,
            "heading": latest_loc.heading if latest_loc else 0.0,
            "speed_kmh": latest_loc.speed if latest_loc else 0.0,
            "accuracy_meters": latest_loc.accuracy if latest_loc else 10.0,
            "remaining_distance_km": round(remaining_dist_km, 2),
            "eta_minutes": eta_minutes,
            "eta_provider": eta_provider,
            "vehicle_class": vehicle_class,
            "is_road_network_routed": bool(eta_info.get("is_road_network_routed", False)),
            "is_approximate_fallback": bool(eta_info.get("is_approximate_fallback", True)),
            "is_stale": is_stale,
            "polyline": saved_route.polyline if saved_route else "",
            "waypoints": json.loads(saved_route.waypoints_json) if saved_route else [],
            "last_updated": last_updated_dt.isoformat()
        }


class GeofenceService:
    DWELL_EVENT_COOLDOWN_SECONDS = 60

    @staticmethod
    async def evaluate_geofences(
        db: AsyncSession,
        driver_id: str,
        latitude: float,
        longitude: float,
        ride_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        # Fetch active geofences overlapping the driver's coordinate bbox (or missing bbox).
        bbox_filter = or_(
            GeofenceZone.bbox_min_lat.is_(None),
            GeofenceZone.bbox_max_lat.is_(None),
            GeofenceZone.bbox_min_lng.is_(None),
            GeofenceZone.bbox_max_lng.is_(None),
            and_(
                GeofenceZone.bbox_max_lat >= latitude,
                GeofenceZone.bbox_min_lat <= latitude,
                GeofenceZone.bbox_max_lng >= longitude,
                GeofenceZone.bbox_min_lng <= longitude,
            ),
        )
        stmt = select(GeofenceZone).where(GeofenceZone.is_active.is_(True), bbox_filter)
        res = await db.execute(stmt)
        zones = res.scalars().all()

        events: List[Dict[str, Any]] = []
        reserved_keys: List[str] = []
        records_to_persist = 0
        try:
            for zone in zones:
                if (
                    str(zone.zone_type or "").strip().upper() == "SERVICE_AREA"
                    and str(getattr(zone, "workflow_status", "") or "").strip().upper() != "ACTIVE"
                ):
                    from fastapi import HTTPException
                    raise HTTPException(
                        status_code=503,
                        detail=f"Active service area '{zone.name}' has inconsistent approval state; telemetry checks are blocked.",
                    )
                try:
                    polygon = parse_stored_geometry(zone.coordinates_json)
                    is_inside = point_in_polygon(latitude, longitude, polygon)

                    if not is_inside:
                        continue

                    # Preserve the response contract: callers still receive every
                    # matching zone, even when its audit write is rate-limited.
                    events.append({
                        "zone_id": zone.id,
                        "zone_name": zone.name,
                        "zone_type": zone.zone_type,
                        "surge_multiplier": zone.surge_multiplier
                    })

                    # GPS arrives every few seconds. Persist a DWELL observation at most
                    # once per driver/zone/ride per minute instead of writing duplicates.
                    ride_scope = ride_id or "no-active-ride"
                    cooldown_key = f"geofence:dwell:{driver_id}:{zone.id}:{ride_scope}"
                    reserved = await redis_client.set(
                        cooldown_key,
                        datetime.now(timezone.utc).isoformat(),
                        ex=GeofenceService.DWELL_EVENT_COOLDOWN_SECONDS,
                        nx=True,
                    )
                    if not reserved:
                        continue
                    reserved_keys.append(cooldown_key)

                    ev = GeofenceEvent(
                        driver_id=driver_id,
                        zone_id=zone.id,
                        ride_id=ride_id,
                        event_type="DWELL",
                        latitude=latitude,
                        longitude=longitude,
                        recorded_at=datetime.now(timezone.utc)
                    )
                    db.add(ev)
                    records_to_persist += 1
                except (TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
                    from fastapi import HTTPException
                    raise HTTPException(
                        status_code=503,
                        detail=f"Active geofence '{zone.name}' has invalid polygon data; telemetry geofence checks are blocked.",
                    ) from exc

            if records_to_persist:
                await db.commit()
        except Exception:
            # Do not leave a cooldown reservation behind if the DB write failed.
            for key in reserved_keys:
                try:
                    await redis_client.delete(key)
                except Exception:
                    logger.warning("Could not release geofence cooldown after persistence failure.")
            raise

        return events


class RouteDeviationService:
    ALERT_EVENT_COOLDOWN_SECONDS = 60

    @staticmethod
    async def check_route_deviation(
        db: AsyncSession,
        ride_id: str,
        driver_id: str,
        current_lat: float,
        current_lng: float,
        threshold_meters: float = 200.0
    ) -> Optional[RouteDeviationEvent]:
        # Get active route
        stmt = select(RideRoute).where(RideRoute.ride_id == ride_id).order_by(desc(RideRoute.created_at)).limit(1)
        res = await db.execute(stmt)
        route = res.scalar_one_or_none()
        if not route:
            return None

        cooldown_key: Optional[str] = None
        try:
            pts = json.loads(route.waypoints_json)
            if not pts:
                return None

            # Avoid allocating a distance list for every GPS ping. Stop as soon as
            # any route point is within tolerance; a deviation needs the full minimum.
            min_dist_m = float("inf")
            for point in pts:
                distance_m = haversine_km(
                    current_lat,
                    current_lng,
                    point["latitude"],
                    point["longitude"],
                ) * 1000.0
                if distance_m <= threshold_meters:
                    return None
                if distance_m < min_dist_m:
                    min_dist_m = distance_m

            if min_dist_m > threshold_meters:
                sev = "CRITICAL" if min_dist_m > 500.0 else "WARNING"
                event = RouteDeviationEvent(
                    ride_id=ride_id,
                    driver_id=driver_id,
                    deviation_meters=round(min_dist_m, 1),
                    latitude=current_lat,
                    longitude=current_lng,
                    severity=sev,
                    resolved=False,
                    recorded_at=datetime.now(timezone.utc)
                )

                # Bound repeat alert writes per severity/ride. Return the current
                # deviation snapshot on suppressed writes so API callers still see it.
                cooldown_key = f"route-deviation:event:{ride_id}:{sev}"
                reserved = await redis_client.set(
                    cooldown_key,
                    event.recorded_at.isoformat(),
                    ex=RouteDeviationService.ALERT_EVENT_COOLDOWN_SECONDS,
                    nx=True,
                )
                if not reserved:
                    return event

                db.add(event)
                await db.commit()
                return event
        except Exception as e:
            if cooldown_key:
                try:
                    await redis_client.delete(cooldown_key)
                except Exception:
                    logger.warning("Could not release route-deviation cooldown after persistence failure.")
            logger.warning(f"Error checking route deviation: {e}")

        return None


class DriverDispatchService:
    @staticmethod
    async def find_nearest_drivers(
        db: AsyncSession,
        pickup_lat: float,
        pickup_lng: float,
        radius_km: float = 5.0,
        limit: int = 10
    ) -> List[Dict[str, Any]]:
        # Fetch available drivers
        stmt = select(DriverAvailability).where(DriverAvailability.status == "AVAILABLE")
        res = await db.execute(stmt)
        avail = res.scalars().all()
        if not avail:
            return []

        driver_ids = [a.driver_id for a in avail]

        # Get latest locations for these drivers
        loc_stmt = select(DriverLocation).where(DriverLocation.driver_id.in_(driver_ids)).order_by(desc(DriverLocation.recorded_at))
        loc_res = await db.execute(loc_stmt)
        locs = loc_res.scalars().all()

        # Deduplicate to latest location per driver
        driver_locs = {}
        for loc in locs:
            if loc.driver_id not in driver_locs:
                driver_locs[loc.driver_id] = loc

        candidates = []
        for d_id, loc in driver_locs.items():
            dist = haversine_km(pickup_lat, pickup_lng, loc.latitude, loc.longitude)
            if dist <= radius_km:
                eta = max(1, int(round((dist / 20.0) * 60.0)))
                candidates.append({
                    "driver_id": d_id,
                    "latitude": loc.latitude,
                    "longitude": loc.longitude,
                    "heading": loc.heading,
                    "distance_km": round(dist, 2),
                    "eta_minutes": eta,
                    "speed": loc.speed
                })

        candidates.sort(key=lambda x: x["distance_km"])
        return candidates[:limit]


class TripHistoryService:
    @staticmethod
    async def get_trip_breadcrumbs(db: AsyncSession, ride_id: str) -> List[Dict[str, Any]]:
        stmt = select(RideLocationHistory).where(RideLocationHistory.ride_id == ride_id).order_by(RideLocationHistory.recorded_at.asc())
        res = await db.execute(stmt)
        crumbs = res.scalars().all()
        results = []
        cumulative_km = 0.0
        for i, c in enumerate(crumbs):
            if i > 0:
                step_dist = haversine_km(crumbs[i - 1].latitude, crumbs[i - 1].longitude, c.latitude, c.longitude)
                cumulative_km += step_dist
            results.append({
                "latitude": c.latitude,
                "longitude": c.longitude,
                "speed_kmh": c.speed_kmh,
                "heading": c.heading,
                "accuracy_meters": c.accuracy_meters,
                "distance_km": round(cumulative_km, 2),
                "recorded_at": c.recorded_at.isoformat() if c.recorded_at else None
            })
        return results


class EmergencyLocationService:
    @staticmethod
    async def record_emergency_ping(
        db: AsyncSession,
        alert_id: str,
        user_id: str,
        latitude: float,
        longitude: float,
        ride_id: Optional[str] = None,
        speed_kmh: Optional[float] = None,
        accuracy_meters: Optional[float] = None,
        battery_level: Optional[float] = None
    ) -> EmergencyLocationEvent:
        event = EmergencyLocationEvent(
            alert_id=alert_id,
            ride_id=ride_id,
            user_id=user_id,
            latitude=latitude,
            longitude=longitude,
            speed_kmh=speed_kmh,
            accuracy_meters=accuracy_meters,
            battery_level=battery_level,
            recorded_at=datetime.now(timezone.utc)
        )
        db.add(event)
        await db.commit()
        await db.refresh(event)
        return event