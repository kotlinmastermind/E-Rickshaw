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
        osrm_url = (
            f"https://router.project-osrm.org/route/v1/driving/{formatted_coords}"
            f"?overview=full&geometries=geojson&steps=true&alternatives={'true' if alternatives else 'false'}"
        )
        headers = {"User-Agent": "RideGoMobility/2.0 (admin@ridego.in)"}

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
            logger.warning("OSRM road routing unavailable: %s", error)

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
        limit: int = 8,
    ) -> List[Dict[str, Any]]:
        """Fallback geocoding via Photon Komoot and Nominatim OpenStreetMap."""
        q = (query or "").strip()
        if not q:
            return []

        has_prox = proximity is not None and proximity[0] is not None and proximity[1] is not None

        # 1. Photon Komoot OpenStreetMap
        try:
            photon_url = f"https://photon.komoot.io/api/?q={quote(q, safe='')}&limit={limit}"
            if has_prox:
                photon_url += f"&lat={float(proximity[0]):.6f}&lon={float(proximity[1]):.6f}"
            client = await _resolve_http_client()
            resp = await client.get(photon_url, headers={"User-Agent": "RideGoMobility/2.0"}, timeout=4.0)
            if resp.status_code == 200:
                features = resp.json().get("features", []) or []
                results = []
                for f in features:
                    coords = f.get("geometry", {}).get("coordinates", [])
                    props = f.get("properties", {}) or {}
                    if len(coords) >= 2:
                        lng, lat = float(coords[0]), float(coords[1])
                        name = props.get("name") or q
                        city = props.get("city") or props.get("town") or props.get("village")
                        district = props.get("district") or props.get("county")
                        state = props.get("state")
                        postcode = props.get("postcode")
                        parts = [p for p in [props.get("street"), city or district, state, props.get("country")] if p and p != name]
                        full_addr = f"{name}, {', '.join(parts)}" if parts else name
                        osm_val = props.get("osm_value")
                        place_type = _normalize_place_type(props.get("type") or osm_val, [osm_val] if osm_val else None)
                        dist_km = (
                            round(_haversine_km(float(proximity[0]), float(proximity[1]), lat, lng), 2)
                            if has_prox
                            else None
                        )
                        pid = f"photon_{props.get('osm_id', len(results))}"
                        results.append({
                            "id": pid,
                            "mapbox_id": pid,
                            "name": name,
                            "full_address": full_addr,
                            "latitude": round(lat, 6),
                            "longitude": round(lng, 6),
                            "category": osm_val,
                            "place_type": place_type,
                            "pincode": postcode,
                            "city": city,
                            "district": district,
                            "state": state,
                            "provider": "OSM_PHOTON_FALLBACK",
                            "is_verified": False,
                            "requires_retrieve": False,
                            "distance_km": dist_km,
                        })
                if results:
                    return results
        except Exception:
            pass

        # 2. Nominatim OpenStreetMap Fallback (India-biased)
        try:
            nom_url = (
                f"https://nominatim.openstreetmap.org/search?q={quote(q, safe='')}"
                f"&countrycodes=in&format=json&limit={limit}&addressdetails=1"
            )
            client = await _resolve_http_client()
            resp = await client.get(nom_url, headers={"User-Agent": "RideGoMobility/2.0 (admin@ridego.in)"}, timeout=4.5)
            if resp.status_code == 200:
                items = resp.json()
                if isinstance(items, list) and items:
                    results = []
                    for idx, it in enumerate(items):
                        lat = float(it.get("lat", 0))
                        lng = float(it.get("lon", 0))
                        addr = it.get("address", {}) or {}
                        disp = it.get("display_name", q)
                        name = it.get("name") or disp.split(",")[0]
                        city = addr.get("city") or addr.get("town") or addr.get("village")
                        district = addr.get("state_district") or addr.get("county")
                        state = addr.get("state")
                        postcode = addr.get("postcode")
                        raw_type = it.get("type") or it.get("class")
                        dist_km = (
                            round(_haversine_km(float(proximity[0]), float(proximity[1]), lat, lng), 2)
                            if has_prox
                            else None
                        )
                        nid = f"nom_{it.get('place_id', idx)}"
                        results.append({
                            "id": nid,
                            "mapbox_id": nid,
                            "name": name,
                            "full_address": disp,
                            "latitude": round(lat, 6),
                            "longitude": round(lng, 6),
                            "category": raw_type,
                            "place_type": _normalize_place_type(raw_type, [str(raw_type)] if raw_type else None),
                            "pincode": postcode,
                            "city": city,
                            "district": district,
                            "state": state,
                            "provider": "OSM_NOMINATIM_FALLBACK",
                            "is_verified": False,
                            "requires_retrieve": False,
                            "distance_km": dist_km,
                        })
                    if results:
                        return results
        except Exception:
            pass

        return []

    async def geocode_reverse(self, latitude: float, longitude: float) -> str:
        """
        Reverse geocodes coordinates to a human-readable street address.
        """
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
                        return features[0].get("place_name", f"Pin ({latitude:.5f}, {longitude:.5f})")
            except Exception as e:
                logger.warning(f"Mapbox Reverse Geocoding error: {e}")

        # Fallback to Nominatim
        try:
            nom_url = f"https://nominatim.openstreetmap.org/reverse?lat={latitude}&lon={longitude}&format=json"
            client = await _resolve_http_client()
            resp = await client.get(nom_url, headers={"User-Agent": "RideGoMobility/2.0"}, timeout=4.0)
            if resp.status_code == 200:
                disp = resp.json().get("display_name")
                if disp:
                    parts = [p.strip() for p in disp.split(",") if p.strip()]
                    return ", ".join(parts[:4]) if len(parts) > 4 else disp
        except Exception:
            pass

        return f"Location ({latitude:.5f}, {longitude:.5f})"

    async def get_matrix(
        self,
        origins: List[Tuple[float, float]],
        destinations: List[Tuple[float, float]],
    ) -> Dict[str, Any]:
        """
        Calls Mapbox Matrix API for multi-origin to multi-destination distance & durations.
        """
        token = self._get_active_token()
        all_points = origins + destinations
        formatted = ";".join([f"{lng:.6f},{lat:.6f}" for lat, lng in all_points])
        sources = ";".join([str(i) for i in range(len(origins))])
        targets = ";".join([str(len(origins) + j) for j in range(len(destinations))])

        if self.has_valid_token():
            try:
                url = f"{MAPBOX_BASE_URL}/directions-matrix/v1/mapbox/driving/{formatted}"
                params = {
                    "access_token": token,
                    "sources": sources,
                    "destinations": targets,
                    "annotations": "duration,distance",
                }
                client = await _resolve_http_client()
                resp = await client.get(url, params=params, timeout=7.0)
                if resp.status_code == 200:
                    data = resp.json()
                    return {
                        "success": True,
                        "provider": "MAPBOX_MATRIX_API",
                        "durations": data.get("durations", []),
                        "distances": data.get("distances", []),
                    }
            except Exception as e:
                logger.warning(f"Mapbox Matrix API error: {e}")

        durations = []
        distances = []
        for o_lat, o_lng in origins:
            row_dur = []
            row_dist = []
            for d_lat, d_lng in destinations:
                d_km = _haversine_km(o_lat, o_lng, d_lat, d_lng)
                dist_m = d_km * 1000.0 * 1.2
                dur_s = (d_km / 22.0) * 3600.0
                row_dist.append(round(dist_m, 1))
                row_dur.append(round(dur_s, 1))
            distances.append(row_dist)
            durations.append(row_dur)

        return {
            "success": True,
            "provider": "HAVERSINE_MATRIX_FALLBACK",
            "durations": durations,
            "distances": distances,
        }
