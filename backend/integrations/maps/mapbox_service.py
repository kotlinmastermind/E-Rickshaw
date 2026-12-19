"""
Mapbox Core Web Services Integration for RideGo.
Handles Directions API (driving-traffic), Search Box API v1 (suggest/retrieve),
Geocoding v5 (India-wide), Matrix, and Map Matching APIs
with shared HTTPX client pooling, Redis caching, usage logging, and graceful fallbacks.
"""
import hashlib
import inspect
import json
import logging
import math
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from backend.core.config import settings
from backend.infrastructure.cache.redis_client import redis_client
from backend.infrastructure.http.client import get_http_client

logger = logging.getLogger("backend.integrations.mapbox")

MAPBOX_BASE_URL = "https://api.mapbox.com"
INDIA_SEARCH_TYPES = "poi,address,place,locality,neighborhood,district,postcode"
INDIA_GEOCODE_TYPES = "address,poi,place,locality,neighborhood,district,postcode"
SEARCH_BOX_SUGGEST_TTL_SECONDS = 300
SEARCH_BOX_RETRIEVE_TTL_SECONDS = 3600


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return r * c


def _normalize_place_type(raw_type: Optional[str], categories: Optional[List[str]] = None) -> str:
    cat_str = " ".join(c.lower() for c in (categories or []) if c)
    if any(k in cat_str for k in ("hospital", "clinic", "medical", "pharmacy")):
        return "HOSPITAL"
    if any(k in cat_str for k in ("transit", "station", "metro", "airport", "bus", "railway")):
        return "TRANSIT"
    if any(k in cat_str for k in ("shop", "mall", "market", "store", "supermarket")):
        return "SHOP"

    t = (raw_type or "").strip().lower()
    mapping = {
        "postcode": "PINCODE",
        "place": "CITY",
        "district": "DISTRICT",
        "locality": "LOCALITY",
        "neighborhood": "LOCALITY",
        "address": "ADDRESS",
        "poi": "LANDMARK",
        "village": "VILLAGE",
        "hamlet": "VILLAGE",
        "town": "CITY",
        "city": "CITY",
        "hospital": "HOSPITAL",
        "station": "TRANSIT",
        "shop": "SHOP",
    }
    return mapping.get(t, t.upper() if t else "LANDMARK")


def _extract_geocoding_context(feature: Dict[str, Any]) -> Dict[str, Optional[str]]:
    ctx: Dict[str, Optional[str]] = {
        "pincode": None,
        "city": None,
        "district": None,
        "state": None,
        "locality": None,
    }
    for item in feature.get("context", []) or []:
        cid = str(item.get("id", ""))
        text = item.get("text")
        if not text:
            continue
        if cid.startswith("postcode"):
            ctx["pincode"] = text
        elif cid.startswith("locality"):
            ctx["locality"] = text
        elif cid.startswith("place"):
            ctx["city"] = text
        elif cid.startswith("district"):
            ctx["district"] = text
        elif cid.startswith("region"):
            ctx["state"] = text

    place_types = feature.get("place_type") or []
    primary_type = place_types[0] if place_types else None
    if primary_type == "postcode" and not ctx["pincode"]:
        ctx["pincode"] = feature.get("text")
    elif primary_type == "place" and not ctx["city"]:
        ctx["city"] = feature.get("text")
    elif primary_type == "district" and not ctx["district"]:
        ctx["district"] = feature.get("text")
    return ctx


def _extract_search_box_context(context: Any) -> Dict[str, Optional[str]]:
    ctx: Dict[str, Optional[str]] = {
        "pincode": None,
        "city": None,
        "district": None,
        "state": None,
        "locality": None,
    }
    if not isinstance(context, dict):
        return ctx
    if isinstance(context.get("postcode"), dict):
        ctx["pincode"] = context["postcode"].get("name")
    if isinstance(context.get("locality"), dict):
        ctx["locality"] = context["locality"].get("name")
    if isinstance(context.get("place"), dict):
        ctx["city"] = context["place"].get("name")
    if isinstance(context.get("district"), dict):
        ctx["district"] = context["district"].get("name")
    if isinstance(context.get("region"), dict):
        ctx["state"] = context["region"].get("name")
    return ctx


async def _resolve_http_client() -> httpx.AsyncClient:
    client = get_http_client()
    if inspect.isawaitable(client):
        client = await client
    return client


async def _log_map_api_usage(
    service_name: str,
    endpoint: str,
    query_params: Dict[str, Any],
    response_status: int,
    latency_ms: float,
    billable_units: int = 1,
    db: Optional[Any] = None,
) -> None:
    """Best-effort usage telemetry logging to MapApiUsageLog; never raises."""
    try:
        from backend.domain.models import MapApiUsageLog
        from backend.infrastructure.database.session import async_session_maker

        sanitized = {
            k: v for k, v in (query_params or {}).items()
            if k not in ("access_token", "token", "secret")
        }
        log_row = MapApiUsageLog(
            service_name=service_name,
            endpoint=endpoint[:128],
            query_params_json=json.dumps(sanitized, default=str),
            response_status=int(response_status),
            latency_ms=round(float(latency_ms), 2),
            billable_units=int(billable_units),
        )
        if db is not None:
            db.add(log_row)
            await db.flush()
            return

        async with async_session_maker() as session:
            session.add(log_row)
            await session.commit()
    except Exception as exc:
        logger.debug("MapApiUsageLog write skipped due to error: %s", exc)


class MapboxService:
    """Enterprise client for Mapbox Web Services APIs."""

    def __init__(self, token: Optional[str] = None):
        if token is not None:
            self.secret_token = token
            self.public_token = token
        else:
            self.secret_token = settings.MAPBOX_SECRET_TOKEN or settings.MAPBOX_PUBLIC_TOKEN or ""
            self.public_token = settings.MAPBOX_PUBLIC_TOKEN or self.secret_token

    def _get_active_token(self) -> str:
        return (self.secret_token or self.public_token or "").strip()

    def has_valid_token(self) -> bool:
        t = self._get_active_token()
        if not t or "dummy" in t.lower():
            return False
        return bool(t.startswith("pk.") or t.startswith("sk."))

    @staticmethod
    def _format_maneuver_instruction(maneuver: Dict[str, Any], road_name: str = "") -> str:
        """Build an explicit, speakable maneuver instead of returning only a road name."""
        explicit = str(maneuver.get("instruction") or "").strip()
        if explicit:
            return explicit

        kind = str(maneuver.get("type") or "continue").strip().lower().replace("_", " ")
        modifier = str(maneuver.get("modifier") or "").strip().lower().replace("_", " ")
        road = str(road_name or "").strip()
        direction = modifier or "straight"
        onto = f" onto {road}" if road else ""
        on_road = f" on {road}" if road else ""

        if kind == "arrive":
            return "Arrive at the destination"
        if kind == "depart":
            return f"Head {direction}{on_road}"
        if kind in {"uturn", "u turn"} or "uturn" in modifier:
            return f"Make a U-turn{onto}"
        if kind in {"turn", "end of road", "fork"}:
            verb = "At the fork, keep" if kind == "fork" else "Turn"
            if kind == "end of road":
                verb = "At the end of the road, turn"
            return f"{verb} {direction}{onto}"
        if kind in {"on ramp", "off ramp", "merge"}:
            verb = {"on ramp": "Take the ramp", "off ramp": "Take the exit", "merge": "Merge"}[kind]
            return f"{verb} {direction}{onto}"
        if kind in {"roundabout", "rotary"}:
            exit_number = maneuver.get("exit")
            exit_text = f" and take exit {exit_number}" if exit_number is not None else ""
            return f"Enter the roundabout{exit_text}{onto}"
        if kind in {"new name", "continue", "notification"}:
            return f"Continue{on_road}" if road else "Continue straight"
        return f"Continue {direction}{on_road}" if road else f"Continue {direction}"

    @staticmethod
    def _serialize_directions_route(
        route: Dict[str, Any],
        *,
        provider: str,
        route_index: int,
        latency_ms: float,
    ) -> Dict[str, Any]:
        geometry = route.get("geometry") or {}
        coordinates = geometry.get("coordinates") if isinstance(geometry, dict) else []
        points = [
            {"latitude": round(float(coord[1]), 6), "longitude": round(float(coord[0]), 6)}
            for coord in (coordinates or [])
            if isinstance(coord, (list, tuple)) and len(coord) >= 2
        ]
        polyline = ";".join(f"{point['latitude']},{point['longitude']}" for point in points)

        steps = []
        for leg in route.get("legs", []) or []:
            for step in leg.get("steps", []) or []:
                maneuver = step.get("maneuver") or {}
                road_name = str(step.get("name") or "").strip()
                steps.append({
                    "instruction": MapboxService._format_maneuver_instruction(maneuver, road_name),
                    "maneuver": str(maneuver.get("type") or "continue"),
                    "modifier": str(maneuver.get("modifier") or "straight"),
                    "road_name": road_name,
                    "distance_meters": round(float(step.get("distance", 0.0)), 1),
                    "duration_seconds": round(float(step.get("duration", 0.0)), 1),
                })

        return {
            "route_index": route_index,
            "route_label": "Fastest route" if route_index == 0 else f"Alternative {route_index}",
            "distance_km": round(float(route.get("distance", 0.0)) / 1000.0, 2),
            "duration_minutes": round(float(route.get("duration", 0.0)) / 60.0, 1),
            "polyline": polyline,
            "points": points,
            "steps": steps,
            "provider": provider,
            "latency_ms": round(latency_ms, 2),
        }

    async def get_directions(
        self,
        coordinates: List[Tuple[float, float]],  # List of (latitude, longitude)
        profile: str = "mapbox/driving-traffic",  # or "mapbox/driving"
        geometries: str = "geojson",
        steps: bool = True,
        overview: str = "full",
        alternatives: bool = False,
        allow_estimated_fallback: bool = True,
    ) -> Dict[str, Any]:
        """Return road-network route geometry, optionally including up to two real alternatives.

        When ``allow_estimated_fallback`` is false, an unavailable road router is reported
        as unavailable; no straight-line or interpolated geometry is presented as a road.
        """
        if len(coordinates) < 2:
            return {"success": False, "provider": "NO_ROAD_ROUTE", "error": "At least two coordinates are required", "points": [], "routes": []}

        token = self._get_active_token()
        formatted_coords = ";".join([f"{lng:.6f},{lat:.6f}" for lat, lng in coordinates])
        url = f"{MAPBOX_BASE_URL}/directions/v5/{profile}/{formatted_coords}"
        params = {
            "access_token": token,
            "geometries": geometries,
            "steps": str(steps).lower(),
            "overview": overview,
            "annotations": "duration,distance,speed",
            "alternatives": str(alternatives).lower(),
        }

        start_time = time.time()
        if self.has_valid_token():
            try:
                client = await _resolve_http_client()
                response = await client.get(url, params=params, timeout=10.0)
                latency_ms = (time.time() - start_time) * 1000.0
                if response.status_code == 200:
                    routes = response.json().get("routes", [])
                    serialized = [
                        self._serialize_directions_route(
                            route,
                            provider="MAPBOX_DIRECTIONS_API",
                            route_index=index,
                            latency_ms=latency_ms,
                        )
                        for index, route in enumerate(routes[:3])
                    ]
                    if serialized and len(serialized[0]["points"]) >= 2:
                        return {
                            **serialized[0],
                            "success": True,
                            "routes": serialized,
                            "alternatives": serialized[1:],
                        }
            except Exception as error:
                logger.warning("Mapbox Directions API error: %s; trying OSRM road routing", error)

        return await self._fallback_driving_route(
            coordinates,
            alternatives=alternatives,
            allow_estimated_fallback=allow_estimated_fallback,
        )

    async def _fallback_driving_route(
        self,
        coordinates: List[Tuple[float, float]],
        *,
        alternatives: bool = False,
        allow_estimated_fallback: bool = True,
    ) -> Dict[str, Any]:
        """Use OSRM road geometry; only retain approximate geometry for legacy callers that opt in."""
        if len(coordinates) < 2:
            return {"success": False, "provider": "NO_ROAD_ROUTE", "error": "At least two coordinates are required", "points": [], "routes": []}

        formatted_coords = ";".join([f"{lng:.6f},{lat:.6f}" for lat, lng in coordinates])
        osrm_base = (settings.OSRM_ROUTING_BASE_URL or "").strip().rstrip("/")
        if osrm_base:
            osrm_url = (
                f"{osrm_base}/route/v1/driving/{formatted_coords}"
                f"?overview=full&geometries=geojson&steps=true&alternatives={'true' if alternatives else 'false'}"
            )
            headers = {"User-Agent": "VaisentraMobility/1.0"}
            try:
                client = await _resolve_http_client()
                response = await client.get(osrm_url, headers=headers, timeout=8.0)
                if response.status_code == 200:
                    routes = response.json().get("routes", [])
                    serialized = [
                        self._serialize_directions_route(
                            route,
                            provider="OSRM_ROAD_FALLBACK",
                            route_index=index,
                            latency_ms=120.0,
                        )
                        for index, route in enumerate(routes[:3])
                    ]
                    if serialized and len(serialized[0]["points"]) >= 2:
                        return {
                            **serialized[0],
                            "success": True,
                            "routes": serialized,
                            "alternatives": serialized[1:],
                        }
            except Exception as error:
                logger.warning("Configured OSRM road routing unavailable: %s", error)

        if not allow_estimated_fallback:
            return {
                "success": False,
                "provider": "NO_ROAD_ROUTE",
                "error": "Road-network routing is temporarily unavailable for these locations.",
                "distance_km": 0.0,
                "duration_minutes": 0.0,
                "polyline": "",
                "points": [],
                "steps": [],
                "routes": [],
                "alternatives": [],
            }

        origin_lat, origin_lng = coordinates[0]
        dest_lat, dest_lng = coordinates[-1]
        straight_distance_km = _haversine_km(origin_lat, origin_lng, dest_lat, dest_lng)
        distance_km = round(max(straight_distance_km * 1.25, 0.5), 2)
        duration_minutes = round(max((distance_km / 22.0) * 60.0, 3.0), 1)
        points = [
            {"latitude": round(origin_lat, 6), "longitude": round(origin_lng, 6)},
            {"latitude": round(dest_lat, 6), "longitude": round(dest_lng, 6)},
        ]
        polyline = ";".join(f"{point['latitude']},{point['longitude']}" for point in points)
        return {
            "success": True,
            "provider": "GEODESIC_DIRECT_ESTIMATE",
            "distance_km": distance_km,
            "duration_minutes": duration_minutes,
            "polyline": polyline,
            "points": points,
            "steps": [
                {"instruction": "Estimated direct distance only; road routing is unavailable", "maneuver": "approximate", "distance_meters": distance_km * 1000.0},
            ],
            "routes": [],
            "alternatives": [],
            "latency_ms": 1.0,
            "is_approximate": True,
        }

    # =========================================================================
    # MAPBOX SEARCH BOX API v1: SUGGEST & RETRIEVE (MAP-001)
    # =========================================================================
    async def search_box_suggest(
        self,
        query: str,
        session_token: str,
        proximity: Optional[Tuple[float, float]] = None,
        country: str = "IN",
        types: str = INDIA_SEARCH_TYPES,
        language: str = "en",
        limit: int = 8,
        db: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """
        Calls Mapbox Search Box API v1 `/suggest` for rich POI, village, locality,
        hospital, shop, transit, and Indian PIN code suggestions.
        """
        q = (query or "").strip()
        sess = (session_token or "").strip()
        if not q or not sess or not self.has_valid_token():
            return []

        prox_key = (
            f"{round(float(proximity[0]), 3)}_{round(float(proximity[1]), 3)}"
            if proximity is not None and proximity[0] is not None and proximity[1] is not None
            else "none"
        )
        q_hash = hashlib.sha256(f"{q.lower()}|{country}|{types}|{language}|{limit}|{prox_key}".encode("utf-8")).hexdigest()[:24]
        cache_key = f"places:sb:suggest:{q_hash}"

        cached = await redis_client.get_json(cache_key)
        if isinstance(cached, list):
            return cached

        url = f"{MAPBOX_BASE_URL}/search/searchbox/v1/suggest"
        params: Dict[str, Any] = {
            "q": q,
            "access_token": self._get_active_token(),
            "session_token": sess,
            "country": country,
            "types": types,
            "language": language,
            "limit": limit,
        }
        if proximity is not None and proximity[0] is not None and proximity[1] is not None:
            params["proximity"] = f"{float(proximity[1]):.6f},{float(proximity[0]):.6f}"

        start_time = time.time()
        status_code = 0
        try:
            client = await _resolve_http_client()
            resp = await client.get(url, params=params, timeout=5.0)
            status_code = resp.status_code
            latency_ms = (time.time() - start_time) * 1000.0
            await _log_map_api_usage(
                service_name="MAPBOX_SEARCH_BOX_V1",
                endpoint="/search/searchbox/v1/suggest",
                query_params={"q": q, "country": country, "types": types, "limit": limit, "proximity": prox_key},
                response_status=status_code,
                latency_ms=latency_ms,
                billable_units=1,
                db=db,
            )
            if status_code != 200:
                return []

            data = resp.json()
            suggestions = data.get("suggestions", []) or []
            results: List[Dict[str, Any]] = []
            for s in suggestions:
                mapbox_id = s.get("mapbox_id") or ""
                if not mapbox_id:
                    continue
                name = s.get("name") or s.get("name_preferred") or q
                full_addr = s.get("full_address") or s.get("place_formatted") or s.get("address") or name
                coords = s.get("coordinates") if isinstance(s.get("coordinates"), dict) else {}
                lat_val = coords.get("latitude")
                lng_val = coords.get("longitude")
                lat = round(float(lat_val), 6) if lat_val is not None else None
                lng = round(float(lng_val), 6) if lng_val is not None else None

                poi_cats = s.get("poi_category") or []
                if isinstance(poi_cats, str):
                    poi_cats = [poi_cats]
                ctx = _extract_search_box_context(s.get("context"))
                raw_type = s.get("feature_type")
                place_type = _normalize_place_type(raw_type, poi_cats)
                category = poi_cats[0] if poi_cats else (s.get("maki") or raw_type)

                dist_km = None
                if s.get("distance") is not None:
                    try:
                        dist_km = round(float(s["distance"]) / 1000.0, 2)
                    except (TypeError, ValueError):
                        dist_km = None
                elif lat is not None and lng is not None and proximity is not None:
                    dist_km = round(_haversine_km(float(proximity[0]), float(proximity[1]), lat, lng), 2)

                results.append({
                    "id": mapbox_id,
                    "mapbox_id": mapbox_id,
                    "name": name,
                    "full_address": full_addr,
                    "latitude": lat,
                    "longitude": lng,
                    "category": category,
                    "place_type": place_type,
                    "pincode": ctx["pincode"],
                    "city": ctx["city"],
                    "district": ctx["district"],
                    "state": ctx["state"],
                    "provider": "MAPBOX_SEARCH_BOX_V1",
                    "is_verified": False,
                    "requires_retrieve": (lat is None or lng is None),
                    "distance_km": dist_km,
                })

            if results:
                await redis_client.set_json(cache_key, results, ex=SEARCH_BOX_SUGGEST_TTL_SECONDS)
            return results
        except Exception as exc:
            latency_ms = (time.time() - start_time) * 1000.0
            await _log_map_api_usage(
                service_name="MAPBOX_SEARCH_BOX_V1",
                endpoint="/search/searchbox/v1/suggest",
                query_params={"q": q, "country": country, "error": str(exc)[:80]},
                response_status=status_code or 500,
                latency_ms=latency_ms,
                billable_units=0,
                db=db,
            )
            logger.warning(f"Mapbox Search Box suggest error: {exc}")
            return []

    async def search_box_retrieve(
        self,
        mapbox_id: str,
        session_token: str,
        db: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Calls Mapbox Search Box API v1 `/retrieve/{mapbox_id}` to resolve coordinates
        and structured address metadata for a selected suggestion.
        """
        mid = (mapbox_id or "").strip()
        sess = (session_token or "").strip()
        if not mid or not sess or not self.has_valid_token():
            return None

        cache_key = f"places:sb:retrieve:{mid}"
        cached = await redis_client.get_json(cache_key)
        if isinstance(cached, dict):
            return cached

        url = f"{MAPBOX_BASE_URL}/search/searchbox/v1/retrieve/{quote(mid, safe='')}"
        params = {
            "access_token": self._get_active_token(),
            "session_token": sess,
        }

        start_time = time.time()
        status_code = 0
        try:
            client = await _resolve_http_client()
            resp = await client.get(url, params=params, timeout=5.0)
            status_code = resp.status_code
            latency_ms = (time.time() - start_time) * 1000.0
            await _log_map_api_usage(
                service_name="MAPBOX_SEARCH_BOX_V1",
                endpoint="/search/searchbox/v1/retrieve",
                query_params={"mapbox_id": mid},
                response_status=status_code,
                latency_ms=latency_ms,
                billable_units=1,
                db=db,
            )
            if status_code != 200:
                return None

            data = resp.json()
            features = data.get("features", []) or []
            if not features:
                return None

            feat = features[0]
            props = feat.get("properties", {}) or {}
            geom = feat.get("geometry", {}) or {}
            coords = geom.get("coordinates", []) or []
            prop_coords = props.get("coordinates", {}) or {}

            if len(coords) >= 2:
                lng, lat = float(coords[0]), float(coords[1])
            elif prop_coords.get("latitude") is not None and prop_coords.get("longitude") is not None:
                lat = float(prop_coords["latitude"])
                lng = float(prop_coords["longitude"])
            else:
                return None

            poi_cats = props.get("poi_category") or []
            if isinstance(poi_cats, str):
                poi_cats = [poi_cats]
            ctx = _extract_search_box_context(props.get("context"))
            raw_type = props.get("feature_type")
            place_type = _normalize_place_type(raw_type, poi_cats)
            name = props.get("name") or props.get("name_preferred") or mid
            full_addr = props.get("full_address") or props.get("place_formatted") or props.get("address") or name

            resolved = {
                "id": props.get("mapbox_id") or mid,
                "mapbox_id": props.get("mapbox_id") or mid,
                "name": name,
                "full_address": full_addr,
                "latitude": round(lat, 6),
                "longitude": round(lng, 6),
                "category": poi_cats[0] if poi_cats else (props.get("maki") or raw_type),
                "place_type": place_type,
                "pincode": ctx["pincode"],
                "city": ctx["city"],
                "district": ctx["district"],
                "state": ctx["state"],
                "provider": "MAPBOX_SEARCH_BOX_V1",
                "is_verified": True,
                "requires_retrieve": False,
                "distance_km": None,
            }
            await redis_client.set_json(cache_key, resolved, ex=SEARCH_BOX_RETRIEVE_TTL_SECONDS)
            return resolved
        except Exception as exc:
            latency_ms = (time.time() - start_time) * 1000.0
            await _log_map_api_usage(
                service_name="MAPBOX_SEARCH_BOX_V1",
                endpoint="/search/searchbox/v1/retrieve",
                query_params={"mapbox_id": mid, "error": str(exc)[:80]},
                response_status=status_code or 500,
                latency_ms=latency_ms,
                billable_units=0,
                db=db,
            )
            logger.warning(f"Mapbox Search Box retrieve error: {exc}")
            return None

    # =========================================================================
    # GEOCODING v5 INDIA-WIDE & PHOTON/NOMINATIM FALLBACK (MAP-002)
    # =========================================================================
    async def geocode_forward(
        self,
        query: str,
        proximity: Optional[Tuple[float, float]] = None,
        country: str = "IN",
        types: str = INDIA_GEOCODE_TYPES,
        language: str = "en",
        limit: int = 8,
        db: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """
        Geocodes query text across India (addresses, POIs, villages, localities,
        districts, cities, PIN codes) with coordinates. Proximity given as (latitude, longitude).
        """
        token = self._get_active_token()
        q = (query or "").strip()
        if not q:
            return []

        has_prox = proximity is not None and proximity[0] is not None and proximity[1] is not None

        if self.has_valid_token():
            start_time = time.time()
            try:
                url = f"{MAPBOX_BASE_URL}/geocoding/v5/mapbox.places/{quote(q, safe='')}.json"
                params: Dict[str, Any] = {
                    "access_token": token,
                    "autocomplete": "true",
                    "country": country,
                    "language": language,
                    "limit": limit,
                    "types": types,
                }
                if has_prox:
                    params["proximity"] = f"{float(proximity[1]):.6f},{float(proximity[0]):.6f}"

                client = await _resolve_http_client()
                resp = await client.get(url, params=params, timeout=5.0)
                latency_ms = (time.time() - start_time) * 1000.0
                await _log_map_api_usage(
                    service_name="MAPBOX_GEOCODING_V5",
                    endpoint="/geocoding/v5/mapbox.places",
                    query_params={"q": q, "country": country, "types": types, "limit": limit},
                    response_status=resp.status_code,
                    latency_ms=latency_ms,
                    billable_units=1,
                    db=db,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    features = data.get("features", []) or []
                    results = []
                    for f in features:
                        center = f.get("center", [])
                        if len(center) >= 2:
                            lng, lat = float(center[0]), float(center[1])
                            props = f.get("properties", {}) or {}
                            raw_cat = props.get("category")
                            cats = [c.strip() for c in str(raw_cat).split(",") if c.strip()] if raw_cat else []
                            ctx = _extract_geocoding_context(f)
                            f_types = f.get("place_type") or []
                            place_type = _normalize_place_type(f_types[0] if f_types else None, cats)
                            dist_km = (
                                round(_haversine_km(float(proximity[0]), float(proximity[1]), lat, lng), 2)
                                if has_prox
                                else None
                            )
                            feat_id = f.get("id", "")
                            results.append({
                                "id": feat_id,
                                "mapbox_id": feat_id,
                                "name": f.get("text", q),
                                "full_address": f.get("place_name", q),
                                "latitude": round(lat, 6),
                                "longitude": round(lng, 6),
                                "category": raw_cat,
                                "place_type": place_type,
                                "pincode": ctx["pincode"],
                                "city": ctx["city"] or ctx["locality"],
                                "district": ctx["district"],
                                "state": ctx["state"],
                                "provider": "MAPBOX_GEOCODING_API",
                                "is_verified": False,
                                "requires_retrieve": False,
                                "distance_km": dist_km,
                            })
                    if results:
                        return results
            except Exception as e:
                logger.warning(f"Mapbox Geocoding forward error: {e}")

        return await self.fallback_open_geocode(q, proximity=proximity, limit=limit)

    async def fallback_open_geocode(
        self,
        query: str,
        proximity: Optional[Tuple[float, float]] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """Search a configured Photon instance. No public demo endpoint is assumed."""
        q = (query or "").strip()
        photon_base = (settings.OSM_PHOTON_API_URL or "").strip().rstrip("/")
        if not q or not photon_base:
            return []

        limit = max(1, min(int(limit), 20))
        has_prox = proximity is not None and proximity[0] is not None and proximity[1] is not None
        prox_key = (
            f"{round(float(proximity[0]), 3)}_{round(float(proximity[1]), 3)}"
            if has_prox else "none"
        )
        cache_key = f"osm:photon:search:{hashlib.sha256(f'{q.casefold()}|{prox_key}|{limit}'.encode('utf-8')).hexdigest()[:24]}"
        cached = await redis_client.get_json(cache_key)
        if isinstance(cached, list):
            return cached

        params: Dict[str, Any] = {"q": q, "limit": limit, "lang": "default"}
        if has_prox:
            params["lat"] = float(proximity[0])
            params["lon"] = float(proximity[1])
        headers = {"User-Agent": "VaisentraMobility/1.0"}
        if settings.OSM_PHOTON_API_KEY:
            headers["Authorization"] = f"Bearer {settings.OSM_PHOTON_API_KEY}"

        try:
            client = await _resolve_http_client()
            response = await client.get(
                f"{photon_base}/api/",
                params=params,
                headers=headers,
                timeout=4.5,
            )
            if response.status_code != 200:
                return []
            features = response.json().get("features", []) or []
            results: List[Dict[str, Any]] = []
            for feature in features:
                geometry = feature.get("geometry") or {}
                coords = geometry.get("coordinates") or []
                props = feature.get("properties") or {}
                if len(coords) < 2:
                    continue
                try:
                    lng, lat = float(coords[0]), float(coords[1])
                except (TypeError, ValueError):
                    continue
                if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                    continue

                name = str(props.get("name") or props.get("street") or "").strip()
                if not name:
                    continue
                city = props.get("city") or props.get("town") or props.get("village")
                district = props.get("district") or props.get("county")
                state = props.get("state")
                postcode = props.get("postcode")
                country = props.get("country")
                address_parts = [
                    value for value in (
                        props.get("housenumber"), props.get("street"), city or district,
                        state, postcode, country,
                    ) if value and str(value).casefold() != name.casefold()
                ]
                full_address = f"{name}, {', '.join(map(str, address_parts))}" if address_parts else name
                osm_key = str(props.get("osm_key") or "").lower()
                osm_value = str(props.get("osm_value") or props.get("type") or "").lower()
                category = f"{osm_key}:{osm_value}" if osm_key else osm_value
                place_type = _normalize_place_type(
                    "ROAD" if osm_key == "highway" else props.get("type") or osm_value,
                    [category] if category else None,
                )
                if osm_key == "highway":
                    place_type = "ROAD"
                osm_type = str(props.get("osm_type") or "feature").lower()
                osm_id = props.get("osm_id")
                place_id = f"osm_{osm_type}_{osm_id}" if osm_id is not None else (
                    f"photon_{hashlib.sha256(f'{name}|{lat:.6f}|{lng:.6f}'.encode()).hexdigest()[:20]}"
                )
                distance_km = (
                    round(_haversine_km(float(proximity[0]), float(proximity[1]), lat, lng), 2)
                    if has_prox else None
                )
                results.append({
                    "id": place_id,
                    "mapbox_id": place_id,
                    "name": name,
                    "full_address": full_address,
                    "latitude": round(lat, 6),
                    "longitude": round(lng, 6),
                    "category": category or None,
                    "place_type": place_type,
                    "pincode": str(postcode) if postcode else None,
                    "city": city,
                    "district": district,
                    "state": state,
                    "provider": "OPENSTREETMAP_PHOTON",
                    "is_verified": False,
                    "requires_retrieve": False,
                    "distance_km": distance_km,
                    "aliases": [],
                    "source": "OPENSTREETMAP",
                })
            if results:
                await redis_client.set_json(cache_key, results, ex=120)
            return results
        except Exception as exc:
            logger.warning("Configured OSM Photon search failed: %s", exc)
            return []

    async def geocode_reverse(self, latitude: float, longitude: float) -> str:
        """Reverse-geocode with Mapbox first, then the configured self-hosted Photon."""
        token = self._get_active_token()
        if self.has_valid_token():
            try:
                url = f"{MAPBOX_BASE_URL}/geocoding/v5/mapbox.places/{longitude:.6f},{latitude:.6f}.json"
                params = {"access_token": token, "limit": 1, "language": "en"}
                client = await _resolve_http_client()
                resp = await client.get(url, params=params, timeout=5.0)
                if resp.status_code == 200:
                    features = resp.json().get("features", [])
                    if features:
                        return features[0].get("place_name", f"Location ({latitude:.5f}, {longitude:.5f})")
            except Exception as e:
                logger.warning("Mapbox Reverse Geocoding error: %s", e)

        photon_base = (settings.OSM_PHOTON_API_URL or "").strip().rstrip("/")
        if photon_base:
            try:
                params = {"lat": float(latitude), "lon": float(longitude), "lang": "en"}
                headers = {"User-Agent": "VaisentraMobility/1.0"}
                if settings.OSM_PHOTON_API_KEY:
                    headers["Authorization"] = f"Bearer {settings.OSM_PHOTON_API_KEY}"
                client = await _resolve_http_client()
                resp = await client.get(
                    f"{photon_base}/reverse",
                    params=params,
                    headers=headers,
                    timeout=4.5,
                )
                if resp.status_code == 200:
                    features = resp.json().get("features", [])
                    if features:
                        props = features[0].get("properties") or {}
                        name = str(props.get("name") or "").strip()
                        address_parts = [
                            str(value).strip()
                            for value in (
                                props.get("street"),
                                props.get("housenumber"),
                                props.get("locality") or props.get("district"),
                                props.get("city") or props.get("town") or props.get("village"),
                                props.get("state"),
                                props.get("postcode"),
                                props.get("country"),
                            )
                            if value and str(value).strip()
                        ]
                        unique_parts = list(dict.fromkeys(address_parts))
                        if name and unique_parts:
                            return f"{name}, {', '.join(unique_parts)}"
                        if name:
                            return name
                        if unique_parts:
                            return ", ".join(unique_parts)
            except Exception as e:
                logger.warning("Configured Photon reverse-geocoding error: %s", e)

        return f"Location ({latitude:.5f}, {longitude:.5f})"

    async def get_matrix(
        self,
        origins: List[Tuple[float, float]],
        destinations: List[Tuple[float, float]],
        vehicle_class: str = "car",
    ) -> Dict[str, Any]:
        from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

        return await ValhallaRoutingService().get_matrix(
            origins,
            destinations,
            vehicle_class=vehicle_class,
        )
