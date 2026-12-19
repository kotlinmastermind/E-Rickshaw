import inspect
import os
import math
from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, Tuple
from urllib.parse import quote
import httpx
from backend.core.config import settings
from backend.infrastructure.http.client import get_http_client
from backend.integrations.maps.mapbox_service import MapboxService, INDIA_GEOCODE_TYPES


async def _get_pooled_client() -> httpx.AsyncClient:
    client = get_http_client()
    if inspect.isawaitable(client):
        client = await client
    return client

def decode_polyline(polyline_str: str) -> List[Dict[str, float]]:
    index, lat, lng = 0, 0, 0
    coordinates = []
    length = len(polyline_str)
    while index < length:
        shift, result = 0, 0
        while index < length:
            byte = ord(polyline_str[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        dlat = ~(result >> 1) if (result & 1) else (result >> 1)
        lat += dlat

        shift, result = 0, 0
        while index < length:
            byte = ord(polyline_str[index]) - 63
            index += 1
            result |= (byte & 0x1F) << shift
            shift += 5
            if byte < 0x20:
                break
        dlng = ~(result >> 1) if (result & 1) else (result >> 1)
        lng += dlng

        coordinates.append({"latitude": round(lat / 1e5, 6), "longitude": round(lng / 1e5, 6)})
    return coordinates

class RouteDetails:
    def __init__(self, distance_km: float, duration_minutes: float, polyline: str,
                 provider: str = "APPROXIMATE", traffic_aware: bool = False, route_label: str = "Approximate",
                 points: Optional[List[Dict[str, float]]] = None,
                 steps: Optional[List[Dict[str, Any]]] = None):
        self.distance_km = distance_km
        self.duration_minutes = duration_minutes
        self.polyline = polyline
        self.provider = provider
        self.traffic_aware = traffic_aware
        self.route_label = route_label
        self.points = points or []
        self.steps = steps or []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "distance_km": round(self.distance_km, 2),
            "duration_minutes": round(self.duration_minutes, 1),
            "polyline": self.polyline,
            "provider": self.provider,
            "traffic_aware": self.traffic_aware,
            "route_label": self.route_label,
            "points": self.points,
            "steps": self.steps
        }

class MapsProvider(ABC):
    @abstractmethod
    async def get_route(
        self,
        origin_lat: float, origin_lng: float,
        dest_lat: float, dest_lng: float
    ) -> RouteDetails:
        pass

    @abstractmethod
    async def autocomplete_places(self, query: str) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    async def reverse_geocode(self, lat: float, lng: float) -> str:
        pass

    async def get_place_details(self, place_id: str) -> Dict[str, Any]:
        return {"available": False, "provider_verified": False, "message": "Place coordinate verification requires a configured maps provider."}

    async def get_route_alternatives(self, origin_lat: float, origin_lng: float, dest_lat: float, dest_lng: float) -> List[Dict[str, Any]]:
        route = await self.get_route(origin_lat, origin_lng, dest_lat, dest_lng)
        return [{**route.to_dict(), "route_index": 0, "provider_mode": "APPROXIMATE_NOT_LIVE"}]

    async def snap_to_road(self, latitude: float, longitude: float) -> Dict[str, Any]:
        return {"available": False, "provider_verified": False, "message": "Road snapping requires a configured Roads API provider; the selected pin is unchanged."}

    async def snap_path(self, points: List[Dict[str, float]]) -> List[Dict[str, Any]]:
        return [{"latitude": p["latitude"], "longitude": p["longitude"], "original": True} for p in points]

    async def get_isochrone(
        self,
        origin_lat: float,
        origin_lng: float,
        travel_time_minutes: int = 15,
        vehicle_class: str = "e_rickshaw",
    ) -> Dict[str, Any]:
        return {
            "success": False,
            "provider_mode": "NO_ROAD_ISOCHRONE",
            "vehicle_class": vehicle_class,
            "origin": {"latitude": origin_lat, "longitude": origin_lng},
            "travel_time_minutes": travel_time_minutes,
            "polygon": [],
            "features": [],
            "error": "A verified vehicle-aware road isochrone service is not configured.",
        }

    async def validate_address(self, address_line: str, locality: Optional[str] = None, postal_code: Optional[str] = None) -> Dict[str, Any]:
        if not address_line or not address_line.strip():
            return {
                "valid": False,
                "verdict": "INVALID_INPUT",
                "formatted_address": "",
                "components": {},
                "confidence": "NONE",
                "provider_mode": "VALIDATION_REJECTED"
            }
        # Base provider cannot verify addresses without a live geocoding backend.
        return {
            "valid": False,
            "verdict": "UNVERIFIED",
            "formatted_address": f"{address_line}, {locality}" if locality else address_line,
            "components": {
                "street": address_line,
                "locality": locality or "",
                "postal_code": postal_code or "",
                "country": ""
            },
            "confidence": "NONE",
            "provider_mode": "UNCONFIGURED_VALIDATOR"
        }

    async def get_navigation_guidance(self, origin_lat: float, origin_lng: float, dest_lat: float, dest_lng: float) -> Dict[str, Any]:
        route = await self.get_route(origin_lat, origin_lng, dest_lat, dest_lng)
        # Navigation must only publish geometry returned by a road-network router.
        # A geodesic estimate is useful for rough fare estimates, never for turn-by-turn navigation.
        road_route_providers = {
            "MAPBOX_DIRECTIONS_V5",
            "MAPBOX_DIRECTIONS_API",
            "OSRM_WORLDWIDE_DRIVING",
            "VALHALLA_OSM_CAR",
            "VALHALLA_OSM_TWO_WHEELER",
            "VALHALLA_OSM_E_RICKSHAW",
        }
        if route.provider not in road_route_providers or len(route.points) < 2:
            return {
                "success": False,
                "provider_mode": "NO_ROAD_ROUTE",
                "error": "Road-network routing is temporarily unavailable for these locations.",
                "distance_km": 0.0,
                "duration_minutes": 0.0,
                "polyline": "",
                "points": [],
                "steps": [],
            }

        return {
            "success": True,
            "provider_mode": route.provider,
            "distance_km": route.distance_km,
            "duration_minutes": route.duration_minutes,
            "polyline": route.polyline,
            "points": route.points,
            "steps": route.steps,
        }

    def provider_health(self) -> Dict[str, Any]:
        return {"provider": "UNKNOWN", "status": "UNAVAILABLE", "configured": False, "live_data": False}

class WorldwideLiveMapsProvider(MapsProvider):
    """
    Worldwide Live Maps Engine powered by OpenStreetMap, Photon and OSRM (Open Source Routing Machine).
    Uses explicitly configured self-hosted OpenStreetMap Photon/Valhalla services.
    It never relies on public demo endpoints or reports unavailable routing as live.
    """
    def provider_health(self) -> Dict[str, Any]:
        search_configured = bool(settings.OSM_PHOTON_API_URL)
        routing_configured = bool(settings.VALHALLA_BASE_URL)
        any_configured = search_configured or routing_configured
        all_configured = search_configured and routing_configured
        return {
            "provider": "OPENSTREETMAP_SELF_HOSTED",
            "status": "READY" if all_configured else ("PARTIAL" if any_configured else "UNAVAILABLE"),
            "configured": all_configured,
            "live_data": all_configured,
            "checks": {
                "place_search": "CONFIGURED" if search_configured else "MISSING_CONFIGURATION",
                "vehicle_aware_routing": "CONFIGURED" if routing_configured else "MISSING_CONFIGURATION",
                "vector_tiles": "CONFIGURED" if bool(settings.OSM_VECTOR_TILE_TEMPLATE) else "OPTIONAL_NOT_CONFIGURED",
            },
            "message": (
                "Photon search and Valhalla vehicle-aware routing are configured."
                if all_configured else
                "OSM services are only partially configured; search and routing readiness are reported separately."
                if any_configured else
                "OSM search and routing endpoints must be configured; no public demo service is used."
            ),
        }

    async def autocomplete_places(self, query: str) -> List[Dict[str, Any]]:
        q = (query or "").strip()
        if len(q) < 2 or not settings.OSM_PHOTON_API_URL:
            return []
        service = MapboxService(token="")
        items = await service.fallback_open_geocode(q, limit=20)
        return [
            {
                **item,
                "place_id": item.get("id"),
                "address": item.get("full_address") or item.get("name"),
                "lat": item.get("latitude"),
                "lng": item.get("longitude"),
                "coordinates_verified": bool(
                    item.get("latitude") is not None and item.get("longitude") is not None
                ),
                "provider_mode": "OPENSTREETMAP_PHOTON",
            }
            for item in items
        ]

    async def reverse_geocode(self, lat: float, lng: float) -> str:
        return await MapboxService(token="").geocode_reverse(lat, lng)

    async def get_route(
        self,
        origin_lat: float, origin_lng: float,
        dest_lat: float, dest_lng: float
    ) -> RouteDetails:
        from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

        result = await ValhallaRoutingService().get_directions(
            [(origin_lat, origin_lng), (dest_lat, dest_lng)],
            vehicle_class="car",
            alternatives=False,
        )
        if not result.get("success"):
            return RouteDetails(
                distance_km=0.0,
                duration_minutes=0.0,
                polyline="",
                provider="NO_ROAD_ROUTE",
                traffic_aware=False,
                route_label="Verified road route unavailable",
                points=[],
                steps=[],
            )
        return RouteDetails(
            distance_km=float(result.get("distance_km") or 0.0),
            duration_minutes=float(result.get("duration_minutes") or 0.0),
            polyline=str(result.get("polyline") or ""),
            provider=str(result.get("provider") or "VALHALLA_OSM_CAR"),
            traffic_aware=False,
            route_label=str(result.get("route_label") or "OpenStreetMap road route"),
            points=list(result.get("points") or []),
            steps=list(result.get("steps") or []),
        )

    async def get_route_alternatives(
        self,
        origin_lat: float, origin_lng: float,
        dest_lat: float, dest_lng: float
    ) -> List[Dict[str, Any]]:
        from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

        result = await ValhallaRoutingService().get_directions(
            [(origin_lat, origin_lng), (dest_lat, dest_lng)],
            vehicle_class="car",
            alternatives=True,
        )
        return [
            {**route, "provider_mode": route.get("provider"), "traffic_aware": False}
            for route in result.get("routes", [])
        ] if result.get("success") else []

class MapboxProvider(MapsProvider):
    """
    Enterprise Mapbox Web Services Provider.
    Implements:
    - Mapbox Directions API v5 (Driving, Traffic, Steps, Alternatives)
    - Mapbox Geocoding API v5 (Forward Place Autocomplete & Reverse Geocoding)
    - Mapbox Directions Matrix API v1 (Nearest Driver & Multi-point ETA Calculation)
    - Mapbox Isochrone API v1 (Urban Reachability Polygons)
    - Mapbox Map Matching API v5 (Road Snapping)
    """
    def __init__(self, access_token: str):
        self.access_token = (access_token or "").strip()
        self.fallback = WorldwideLiveMapsProvider()
        self._service = MapboxService(token=self.access_token)

    def provider_health(self) -> Dict[str, Any]:
        osm_health = self.fallback.provider_health()
        osm_checks = dict(osm_health.get("checks") or {})
        public_token = (settings.MAPBOX_PUBLIC_TOKEN or "").strip()
        mapbox_basemap_configured = (
            public_token.startswith("pk.")
            and not any(marker in public_token.lower() for marker in ("placeholder", "your_token", "dummy"))
        )
        mapbox_api_configured = self._service.has_valid_token()
        place_search_configured = (
            osm_checks.get("place_search") == "CONFIGURED" or mapbox_api_configured
        )
        checks = {
            **osm_checks,
            "mapbox_basemap": "CONFIGURED" if mapbox_basemap_configured else "MISSING_PUBLIC_TOKEN",
            "mapbox_web_services": "CONFIGURED" if mapbox_api_configured else "MISSING_TOKEN",
            "place_search": "CONFIGURED" if place_search_configured else "MISSING_CONFIGURATION",
        }
        all_ready = (
            mapbox_basemap_configured
            and place_search_configured
            and osm_checks.get("vehicle_aware_routing") == "CONFIGURED"
            and osm_checks.get("vector_tiles") == "CONFIGURED"
        )
        return {
            "provider": "MAPBOX_BASEMAP_OPENSTREETMAP_ROUTING",
            "status": "READY" if all_ready else "PARTIAL",
            "configured": all_ready,
            "live_data": mapbox_api_configured or bool(osm_health.get("live_data")),
            "checks": checks,
            "message": (
                "Mapbox basemap, place search, Valhalla vehicle-aware routing, and OSM vector tiles are configured."
                if all_ready else
                "Map services are only partially configured. Basemap, search, vehicle-aware routing, and vector tiles are reported separately."
            ),
        }

    async def validate_address(
        self,
        address_line: str,
        locality: Optional[str] = None,
        postal_code: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not address_line or not address_line.strip():
            return {
                "valid": False,
                "verdict": "INVALID_INPUT",
                "formatted_address": "",
                "components": {},
                "confidence": "NONE",
                "provider_mode": "MAPBOX_GEOCODING",
            }
        if not self.access_token or "dummy" in self.access_token:
            return await super().validate_address(address_line, locality, postal_code)

        parts = [address_line.strip()]
        if locality and locality.strip():
            parts.append(locality.strip())
        if postal_code and postal_code.strip():
            parts.append(postal_code.strip())
        query = ", ".join(parts)

        url = f"https://api.mapbox.com/geocoding/v5/mapbox.places/{quote(query, safe='')}.json"
        params = {
            "access_token": self.access_token,
            "country": "IN",
            "language": "en",
            "limit": 3,
            "types": INDIA_GEOCODE_TYPES,
        }
        try:
            client = await _get_pooled_client()
            resp = await client.get(url, params=params, timeout=7.0)
            if resp.status_code != 200:
                return {
                    "valid": False,
                    "verdict": "PROVIDER_ERROR",
                    "formatted_address": query,
                    "components": {},
                    "confidence": "NONE",
                    "provider_mode": "MAPBOX_GEOCODING",
                }
            features = resp.json().get("features", [])
            if not features:
                return {
                    "valid": False,
                    "verdict": "NOT_FOUND",
                    "formatted_address": query,
                    "components": {},
                    "confidence": "NONE",
                    "provider_mode": "MAPBOX_GEOCODING",
                }
            top = features[0]
            relevance = float(top.get("relevance", 0.0))
            center = top.get("center", [None, None])
            context = {c.get("id", "").split(".")[0]: c.get("text", "") for c in top.get("context", [])}
            is_valid = relevance >= 0.6 and len(center) == 2 and center[0] is not None
            confidence = "HIGH" if relevance >= 0.85 else ("MEDIUM" if relevance >= 0.6 else "LOW")
            return {
                "valid": is_valid,
                "verdict": "CONFIRMED" if is_valid else "AMBIGUOUS",
                "formatted_address": top.get("place_name", query),
                "coordinates": {"latitude": center[1], "longitude": center[0]} if len(center) == 2 else None,
                "components": {
                    "street": top.get("text", address_line),
                    "locality": context.get("locality") or context.get("place") or locality or "",
                    "state": context.get("region") or "",
                    "postal_code": context.get("postcode") or postal_code or "",
                    "country": context.get("country") or "IN",
                },
                "confidence": confidence,
                "relevance": round(relevance, 3),
                "provider_mode": "MAPBOX_GEOCODING",
            }
        except Exception:
            return {
                "valid": False,
                "verdict": "UNAVAILABLE",
                "formatted_address": query,
                "components": {},
                "confidence": "NONE",
                "provider_mode": "MAPBOX_GEOCODING",
            }

    async def get_route(
        self, origin_lat: float, origin_lng: float, dest_lat: float, dest_lng: float
    ) -> RouteDetails:
        # Legacy provider signature has no vehicle-class parameter, so it uses
        # the conservative car profile on the same OSM graph. All booking/fare/
        # dispatch APIs resolve and pass the actual category through MapRoutingService.
        return await self.fallback.get_route(origin_lat, origin_lng, dest_lat, dest_lng)

    async def get_route_alternatives(
        self, origin_lat: float, origin_lng: float, dest_lat: float, dest_lng: float
    ) -> List[Dict[str, Any]]:
        return await self.fallback.get_route_alternatives(
            origin_lat, origin_lng, dest_lat, dest_lng
        )

    async def autocomplete_places(
        self,
        query: str,
        proximity: Optional[Tuple[float, float]] = None,
        session_token: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        q = (query or "").strip()
        if len(q) < 2:
            return []
        gc_results = await self._service.geocode_forward(
            q,
            proximity=proximity,
            country="IN",
            types=INDIA_GEOCODE_TYPES,
            language="en",
            limit=20,
        )
        return [
            {
                **item,
                "place_id": item.get("id") or f"mb_{item['latitude']}_{item['longitude']}",
                "address": item.get("full_address", item.get("name", q)),
                "lat": item.get("latitude"),
                "lng": item.get("longitude"),
                "coordinates_verified": (
                    item.get("latitude") is not None and item.get("longitude") is not None
                ),
                "provider_mode": (
                    "MAPBOX_GEOCODING_V5"
                    if item.get("provider") == "MAPBOX_GEOCODING_API"
                    else item.get("provider", "MAP_PROVIDER")
                ),
            }
            for item in gc_results
        ]

    async def reverse_geocode(self, lat: float, lng: float) -> str:
        if not self._service.has_valid_token():
            return await self.fallback.reverse_geocode(lat, lng)
        return await self._service.geocode_reverse(lat, lng)

    async def calculate_matrix(
        self,
        origins: List[Dict[str, float]],
        destinations: List[Dict[str, float]],
        vehicle_class: str = "e_rickshaw",
    ) -> Dict[str, Any]:
        from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

        origin_points = [
            (
                float(origin.get("lat", origin.get("latitude"))),
                float(origin.get("lng", origin.get("longitude"))),
            )
            for origin in origins
        ]
        destination_points = [
            (
                float(destination.get("lat", destination.get("latitude"))),
                float(destination.get("lng", destination.get("longitude"))),
            )
            for destination in destinations
        ]
        return await ValhallaRoutingService().get_matrix(
            origin_points,
            destination_points,
            vehicle_class=vehicle_class,
        )

    async def get_isochrone(
        self,
        origin_lat: float,
        origin_lng: float,
        travel_time_minutes: int = 15,
        vehicle_class: str = "e_rickshaw",
    ) -> Dict[str, Any]:
        from backend.integrations.maps.osm_routing_service import ValhallaRoutingService

        return await ValhallaRoutingService().get_isochrone(
            (origin_lat, origin_lng),
            travel_time_minutes=travel_time_minutes,
            vehicle_class=vehicle_class,
            polygons=True,
        )

    async def snap_to_road(self, latitude: float, longitude: float) -> Dict[str, Any]:
        # A driving-only map match cannot establish access for motorcycles or
        # e-rickshaws. Preserve the original point until a vehicle-aware matcher exists.
        return await self.fallback.snap_to_road(latitude, longitude)

    async def get_place_details(
        self,
        place_id: str,
        session_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        if session_token and place_id and self._service.has_valid_token():
            retrieved = await self._service.search_box_retrieve(place_id, session_token)
            if retrieved and retrieved.get("latitude") is not None and retrieved.get("longitude") is not None:
                return {
                    **retrieved,
                    "place_id": retrieved.get("mapbox_id") or place_id,
                    "address": retrieved.get("full_address", retrieved.get("name", "")),
                    "lat": retrieved["latitude"],
                    "lng": retrieved["longitude"],
                    "available": True,
                    "provider_verified": True,
                    "provider_mode": "MAPBOX_SEARCH_BOX_V1",
                }
        return await self.fallback.get_place_details(place_id)

_maps_instance: Optional[MapsProvider] = None

def get_maps_provider() -> MapsProvider:
    global _maps_instance
    if _maps_instance is None:
        token = getattr(settings, "MAPBOX_SECRET_TOKEN", None) or os.getenv("MAPBOX_SECRET_TOKEN") or getattr(settings, "MAPBOX_PUBLIC_TOKEN", None) or os.getenv("MAPBOX_PUBLIC_TOKEN")
        if token and "dummy" not in token:
            _maps_instance = MapboxProvider(token)
        else:
            _maps_instance = MapboxProvider(token or "")
    return _maps_instance

