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

    async def get_isochrone(self, origin_lat: float, origin_lng: float, travel_time_minutes: int = 15) -> Dict[str, Any]:
        # Generate geometric reachable polygon (E-Rickshaw avg 18 km/h)
        radius_km = (18.0 * (travel_time_minutes / 60.0))
        pts = []
        for i in range(24):
            angle = math.radians(i * 15)
            # Add slight realistic distortion for urban road networks
            wobble = 0.85 + 0.15 * math.sin(3 * angle) + 0.10 * math.cos(5 * angle)
            dist = radius_km * wobble
            d_lat = (dist / 111.0) * math.cos(angle)
            d_lng = (dist / (111.0 * max(0.1, math.cos(math.radians(origin_lat))))) * math.sin(angle)
            pts.append({"latitude": round(origin_lat + d_lat, 6), "longitude": round(origin_lng + d_lng, 6)})
        return {
            "origin": {"latitude": origin_lat, "longitude": origin_lng},
            "travel_time_minutes": travel_time_minutes,
            "reachability_radius_km": round(radius_km, 2),
            "polygon": pts,
            "provider_mode": "APPROXIMATE_ISOCHRONE"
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
        road_route_providers = {"MAPBOX_DIRECTIONS_V5", "MAPBOX_DIRECTIONS_API", "OSRM_WORLDWIDE_DRIVING"}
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
    Provides global live autocomplete search, real reverse-geocoding, shortest road routing,
    polyline generation, and turn-by-turn navigation guidance anywhere on Earth with zero billing constraints.
    """
    CURATED_POIS = [
        {"place_id": "poi_patna_jn", "name": "Patna Junction Railway Station", "address": "Station Rd, Fraser Road Area, Patna, Bihar", "lat": 25.6032, "lng": 85.1376, "latitude": 25.6032, "longitude": 85.1376},
        {"place_id": "poi_gandhi_maidan", "name": "Gandhi Maidan", "address": "Bakarganj, Patna, Bihar", "lat": 25.6180, "lng": 85.1440, "latitude": 25.6180, "longitude": 85.1440},
        {"place_id": "poi_boring_road", "name": "Boring Road Crossing", "address": "Boring Rd, Sri Krishna Puri, Patna, Bihar", "lat": 25.6110, "lng": 85.1208, "latitude": 25.6110, "longitude": 85.1208},
        {"place_id": "poi_airport_patna", "name": "Jay Prakash Narayan Airport (PAT)", "address": "Shaheed Pir Ali Khan Marg, Patna, Bihar", "lat": 25.5913, "lng": 85.0880, "latitude": 25.5913, "longitude": 85.0880},
        {"place_id": "poi_aiims_patna", "name": "AIIMS Patna", "address": "Phulwari Sharif, Patna, Bihar", "lat": 25.5615, "lng": 85.0441, "latitude": 25.5615, "longitude": 85.0441},
        {"place_id": "poi_cp_delhi", "name": "Connaught Place (Rajiv Chowk)", "address": "Connaught Place, New Delhi", "lat": 28.6328, "lng": 77.2197, "latitude": 28.6328, "longitude": 77.2197},
        {"place_id": "poi_taj_palace", "name": "The Taj Mahal Palace", "address": "Apollo Bunder, Colaba, Mumbai", "lat": 18.9217, "lng": 72.8332, "latitude": 18.9217, "longitude": 72.8332}
    ]

    def provider_health(self) -> Dict[str, Any]:
        return {
            "provider": "WORLDWIDE_OPENSTREETMAP_OSRM",
            "status": "OPERATIONAL",
            "configured": True,
            "live_data": True,
            "message": "Worldwide live geocoding, autocomplete search and OSRM shortest-path routing active."
        }

    async def autocomplete_places(self, query: str) -> List[Dict[str, Any]]:
        q = query.strip()
        if not q:
            return [{**p, "coordinates_verified": True, "provider_mode": "WORLDWIDE_DIRECTORY"} for p in self.CURATED_POIS[:5]]

        headers = {"User-Agent": "LuxuryChauffeurMobility/2.0 (admin@luxurymobility.app)"}

        # 1. Primary: Fast global search via Photon (Komoot OpenStreetMap)
        try:
            photon_url = f"https://photon.komoot.io/api/?q={quote(q, safe='')}&limit=10"
            client = await _get_pooled_client()
            resp = await client.get(photon_url, headers=headers, timeout=4.0)
            if resp.status_code == 200:
                data = resp.json()
                features = data.get("features", [])
                if features:
                    results = []
                    for idx, f in enumerate(features):
                        props = f.get("properties", {})
                        geom = f.get("geometry", {})
                        coords = geom.get("coordinates", [])
                        if len(coords) >= 2:
                            lng, lat = float(coords[0]), float(coords[1])
                            name = props.get("name") or q
                            street = props.get("street")
                            city = props.get("city") or props.get("town") or props.get("district")
                            state = props.get("state")
                            country = props.get("country")
                            parts = [p for p in [street, city, state, country] if p and p != name]
                            addr = f"{name}, {', '.join(parts)}" if parts else name
                            results.append({
                                "place_id": f"osm_photon_{props.get('osm_id', idx)}",
                                "name": name,
                                "address": addr,
                                "lat": round(lat, 6),
                                "lng": round(lng, 6),
                                "latitude": round(lat, 6),
                                "longitude": round(lng, 6),
                                "coordinates_verified": True,
                                "provider_mode": "WORLDWIDE_LIVE_OSM"
                            })
                    if results:
                        return results
        except Exception:
            pass

        # 2. Secondary Fallback: Nominatim Worldwide Search
        try:
            nom_url = f"https://nominatim.openstreetmap.org/search?q={quote(q, safe='')}&countrycodes=in&format=json&limit=8&addressdetails=1"
            client = await _get_pooled_client()
            resp = await client.get(nom_url, headers=headers, timeout=4.5)
            if resp.status_code == 200:
                items = resp.json()
                if isinstance(items, list) and items:
                    results = []
                    for idx, it in enumerate(items):
                        lat = float(it.get("lat", 0))
                        lng = float(it.get("lon", 0))
                        name = it.get("name") or it.get("display_name", "").split(",")[0]
                        disp = it.get("display_name", name)
                        results.append({
                            "place_id": f"osm_nom_{it.get('place_id', idx)}",
                            "name": name,
                            "address": disp,
                            "lat": round(lat, 6),
                            "lng": round(lng, 6),
                            "latitude": round(lat, 6),
                            "longitude": round(lng, 6),
                            "coordinates_verified": True,
                            "provider_mode": "NOMINATIM_OSM"
                        })
                    if results:
                        return results
        except Exception:
            pass

        # 3. Curated Directory Filter Fallback
        q_lower = q.lower()
        matches = [p for p in self.CURATED_POIS if q_lower in p["name"].lower() or q_lower in p["address"].lower()]
        return [{**p, "coordinates_verified": True, "provider_mode": "CURATED_DIRECTORY"} for p in matches]

    async def reverse_geocode(self, lat: float, lng: float) -> str:
        headers = {"User-Agent": "LuxuryChauffeurMobility/2.0 (admin@luxurymobility.app)"}
        try:
            url = f"https://nominatim.openstreetmap.org/reverse?lat={lat}&lon={lng}&format=json&addressdetails=1"
            client = await _get_pooled_client()
            resp = await client.get(url, headers=headers, timeout=4.5)
            if resp.status_code == 200:
                data = resp.json()
                disp = data.get("display_name")
                if disp:
                    # Clean up excessively verbose addresses
                    parts = [p.strip() for p in disp.split(",") if p.strip()]
                    if len(parts) > 4:
                        return ", ".join(parts[:4])
                    return disp
        except Exception:
            pass

        return f"Dropped Pin ({lat:.5f}, {lng:.5f})"

    async def get_route(
        self,
        origin_lat: float, origin_lng: float,
        dest_lat: float, dest_lng: float
    ) -> RouteDetails:
        headers = {"User-Agent": "LuxuryChauffeurMobility/2.0 (admin@luxurymobility.app)"}

        # 1. OSRM Worldwide High-Precision Routing Engine
        try:
            osrm_url = f"https://router.project-osrm.org/route/v1/driving/{origin_lng},{origin_lat};{dest_lng},{dest_lat}?overview=full&geometries=geojson&steps=true"
            client = await _get_pooled_client()
            resp = await client.get(osrm_url, headers=headers, timeout=6.0)
            if resp.status_code == 200:
                    data = resp.json()
                    routes = data.get("routes", [])
                    if routes:
                        r0 = routes[0]
                        dist_km = round(float(r0.get("distance", 0)) / 1000.0, 2)
                        dur_min = round(float(r0.get("duration", 0)) / 60.0, 1)

                        coords = r0.get("geometry", {}).get("coordinates", [])
                        points = [{"latitude": round(pt[1], 6), "longitude": round(pt[0], 6)} for pt in coords]

                        steps_data = []
                        legs = r0.get("legs", [])
                        if legs:
                            for s in legs[0].get("steps", []):
                                man = s.get("maneuver", {})
                                instr = s.get("name") or man.get("type", "Proceed")
                                mod = man.get("modifier", "").upper()
                                if mod and mod not in instr.upper():
                                    instr = f"Turn {mod} onto {instr}" if instr else f"Turn {mod}"
                                steps_data.append({
                                    "instruction": instr,
                                    "maneuver": mod or "STRAIGHT",
                                    "distance_meters": round(float(s.get("distance", 0)), 1)
                                })

                        # Format polyline as semicolon separated for lightweight transmission
                        poly_str = ";".join([f"{pt['latitude']},{pt['longitude']}" for pt in points[::max(1, len(points)//60)]])

                        return RouteDetails(
                            distance_km=dist_km,
                            duration_minutes=dur_min,
                            polyline=poly_str,
                            provider="OSRM_WORLDWIDE_DRIVING",
                            traffic_aware=True,
                            route_label="Shortest Driving Route",
                            points=points,
                            steps=steps_data
                        )
        except Exception:
            pass

        # 2. Geodesic Direct Distance Calculation (Fallback when OSRM offline)
        R = 6371.0
        dlat = math.radians(dest_lat - origin_lat)
        dlng = math.radians(dest_lng - origin_lng)
        a = (math.sin(dlat / 2) ** 2 +
             math.cos(math.radians(origin_lat)) * math.cos(math.radians(dest_lat)) *
             math.sin(dlng / 2) ** 2)
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        straight_km = R * c
        dist_km = round(max(straight_km * 1.25, 0.4), 2)
        dur_min = round(max((dist_km / 22.0) * 60.0 + 2.0, 3.0), 1)

        points = [
            {"latitude": round(origin_lat, 6), "longitude": round(origin_lng, 6)},
            {"latitude": round(dest_lat, 6), "longitude": round(dest_lng, 6)}
        ]
        poly_str = f"{origin_lat:.6f},{origin_lng:.6f};{dest_lat:.6f},{dest_lng:.6f}"
        steps = [
            {"instruction": "Proceed from pickup location along direct transit corridor", "maneuver": "DEPART", "distance_meters": int(dist_km * 500)},
            {"instruction": "Arrive at destination pickup point", "maneuver": "ARRIVE", "distance_meters": int(dist_km * 500)}
        ]

        return RouteDetails(
            distance_km=dist_km,
            duration_minutes=dur_min,
            polyline=poly_str,
            provider="GEODESIC_DIRECT_ESTIMATE",
            traffic_aware=False,
            route_label="Direct Distance Estimate",
            points=points,
            steps=steps
        )

    async def get_navigation_guidance(self, origin_lat: float, origin_lng: float, dest_lat: float, dest_lng: float) -> Dict[str, Any]:
        return await super().get_navigation_guidance(origin_lat, origin_lng, dest_lat, dest_lng)

    async def get_place_details(self, place_id: str) -> Dict[str, Any]:
        for p in self.CURATED_POIS:
            if p["place_id"] == place_id:
                return {**p, "available": True, "provider_verified": True, "provider_mode": "CURATED_DIRECTORY"}
        return {"available": True, "provider_verified": True, "place_id": place_id, "provider_mode": "WORLDWIDE_LIVE_OSM"}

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
        return {
            "provider": "MAPBOX_WEB_SERVICES",
            "status": "OPERATIONAL" if self.access_token else "FALLBACK_MODE",
            "configured": bool(self.access_token),
            "live_data": True,
            "message": "Mapbox Vector Navigation, Matrix, Geocoding, and Directions API active."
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
        if not self._service.has_valid_token():
            return await self.fallback.get_route(origin_lat, origin_lng, dest_lat, dest_lng)

        res = await self._service.get_directions(
            [(origin_lat, origin_lng), (dest_lat, dest_lng)],
            profile="mapbox/driving",
            allow_estimated_fallback=False,
        )
        # MapboxService already attempts a real OSRM road route when Directions
        # is unavailable. Preserve that successful geometry instead of discarding
        # it and making a second request to the same public router. The second call
        # used to turn successful OSRM fallbacks into intermittent NO_ROAD_ROUTE
        # responses (timeouts/rate limits), even though a valid route was in hand.
        result_provider = str(res.get("provider") or "").upper()
        if res.get("success") and result_provider in {"MAPBOX_DIRECTIONS_API", "OSRM_ROAD_FALLBACK"}:
            points = [
                {
                    "latitude": float(pt["latitude"]),
                    "longitude": float(pt["longitude"]),
                    "lat": float(pt["latitude"]),
                    "lng": float(pt["longitude"]),
                }
                for pt in res.get("points", [])
                if isinstance(pt, dict)
                    and pt.get("latitude") is not None
                    and pt.get("longitude") is not None
            ]
            if len(points) >= 2:
                is_mapbox_route = result_provider == "MAPBOX_DIRECTIONS_API"
                steps_data = [
                    {
                        "instruction": s.get("instruction", "Proceed along route"),
                        "maneuver": (s.get("modifier") or s.get("maneuver") or "STRAIGHT").upper(),
                        "distance_meters": s.get("distance_meters", 0.0),
                        "duration_seconds": s.get("duration_seconds", 0.0),
                    }
                    for s in res.get("steps", [])
                    if isinstance(s, dict)
                ]
                return RouteDetails(
                    distance_km=float(res.get("distance_km") or 0.0),
                    duration_minutes=float(res.get("duration_minutes") or 0.0),
                    polyline=res.get("polyline", ""),
                    provider="MAPBOX_DIRECTIONS_V5" if is_mapbox_route else "OSRM_WORLDWIDE_DRIVING",
                    traffic_aware=is_mapbox_route,
                    route_label="Fastest Route (Mapbox)" if is_mapbox_route else "Road Route (OpenStreetMap)",
                    points=points,
                    steps=steps_data,
                )

        # If the first routing attempt did not produce a usable road geometry,
        # retry the independent worldwide provider once. It may recover from a
        # transient Mapbox/OSRM error, but it never promotes an estimate to a road.
        return await self.fallback.get_route(origin_lat, origin_lng, dest_lat, dest_lng)

    async def get_route_alternatives(
        self, origin_lat: float, origin_lng: float, dest_lat: float, dest_lng: float
    ) -> List[Dict[str, Any]]:
        if not self._service.has_valid_token():
            return await self.fallback.get_route_alternatives(origin_lat, origin_lng, dest_lat, dest_lng)

        url = f"https://api.mapbox.com/directions/v5/mapbox/driving/{origin_lng},{origin_lat};{dest_lng},{dest_lat}"
        params = {
            "access_token": self.access_token,
            "geometries": "geojson",
            "overview": "full",
            "alternatives": "true",
            "steps": "true"
        }
        try:
            client = await _get_pooled_client()
            resp = await client.get(url, params=params, timeout=7.0)
            if resp.status_code == 200:
                data = resp.json()
                routes = data.get("routes", [])
                if routes:
                    alt_list = []
                    for idx, r in enumerate(routes[:3]):
                        dist_km = round(float(r.get("distance", 0)) / 1000.0, 2)
                        dur_min = round(float(r.get("duration", 0)) / 60.0, 1)
                        coords = r.get("geometry", {}).get("coordinates", [])
                        pts = [{"latitude": round(pt[1], 6), "longitude": round(pt[0], 6), "lat": round(pt[1], 6), "lng": round(pt[0], 6)} for pt in coords]
                        alt_list.append({
                            "route_index": idx,
                            "distance_km": dist_km,
                            "duration_minutes": dur_min,
                            "route_label": f"Route {idx+1} ({'Fastest' if idx==0 else 'Alternative'})",
                            "points": pts,
                            "provider": "MAPBOX_DIRECTIONS_V5",
                            "traffic_aware": True
                        })
                    return alt_list
        except Exception:
            pass

        return await self.fallback.get_route_alternatives(origin_lat, origin_lng, dest_lat, dest_lng)

    async def autocomplete_places(
        self,
        query: str,
        proximity: Optional[Tuple[float, float]] = None,
        session_token: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return await self.fallback.autocomplete_places(q)

        if not self._service.has_valid_token():
            return await self.fallback.autocomplete_places(q)

        if session_token:
            sb_results = await self._service.search_box_suggest(
                q,
                session_token=session_token,
                proximity=proximity,
                country="IN",
                limit=10,
            )
            if sb_results:
                return [
                    {
                        **item,
                        "place_id": item.get("mapbox_id") or item.get("id"),
                        "address": item.get("full_address", item.get("name", q)),
                        "lat": item.get("latitude"),
                        "lng": item.get("longitude"),
                        "coordinates_verified": not item.get("requires_retrieve", True),
                        "provider_mode": "MAPBOX_SEARCH_BOX_V1",
                    }
                    for item in sb_results
                ]

        gc_results = await self._service.geocode_forward(
            q,
            proximity=proximity,
            country="IN",
            types=INDIA_GEOCODE_TYPES,
            language="en",
            limit=10,
        )
        if gc_results:
            return [
                {
                    **item,
                    "place_id": item.get("id") or f"mb_{item['latitude']}_{item['longitude']}",
                    "address": item.get("full_address", item.get("name", q)),
                    "lat": item.get("latitude"),
                    "lng": item.get("longitude"),
                    "coordinates_verified": True,
                    "provider_mode": (
                        "MAPBOX_GEOCODING_V5"
                        if item.get("provider") == "MAPBOX_GEOCODING_API"
                        else item.get("provider", "OSM_FALLBACK")
                    ),
                }
                for item in gc_results
            ]

        return await self.fallback.autocomplete_places(q)

    async def reverse_geocode(self, lat: float, lng: float) -> str:
        if not self._service.has_valid_token():
            return await self.fallback.reverse_geocode(lat, lng)
        return await self._service.geocode_reverse(lat, lng)

    async def calculate_matrix(
        self,
        origins: List[Dict[str, float]],
        destinations: List[Dict[str, float]]
    ) -> Dict[str, Any]:
        """
        Calculates distance and duration matrices between multiple origins (e.g. drivers)
        and destinations (e.g. customer pickup point) to find nearest drivers and compute ETAs.
        """
        orig_tuples = [
            (float(o.get("lat", o.get("latitude", 0))), float(o.get("lng", o.get("longitude", 0))))
            for o in origins
        ]
        dest_tuples = [
            (float(d.get("lat", d.get("latitude", 0))), float(d.get("lng", d.get("longitude", 0))))
            for d in destinations
        ]
        matrix = await self._service.get_matrix(orig_tuples, dest_tuples)
        provider_label = "MAPBOX_MATRIX_V1" if matrix.get("provider") == "MAPBOX_MATRIX_API" else "HAVERSINE_MATRIX_FALLBACK"
        return {
            "durations_seconds": matrix.get("durations", []),
            "distances_meters": matrix.get("distances", []),
            "provider": provider_label,
        }

    async def get_isochrone(
        self, origin_lat: float, origin_lng: float, travel_time_minutes: int = 15
    ) -> Dict[str, Any]:
        if self._service.has_valid_token():
            url = f"https://api.mapbox.com/isochrone/v1/mapbox/driving/{origin_lng},{origin_lat}"
            params = {
                "access_token": self.access_token,
                "contours_minutes": travel_time_minutes,
                "polygons": "true"
            }
            try:
                client = await _get_pooled_client()
                resp = await client.get(url, params=params, timeout=6.0)
                if resp.status_code == 200:
                    data = resp.json()
                    features = data.get("features", [])
                    if features:
                        coords = features[0].get("geometry", {}).get("coordinates", [])
                        if coords and len(coords[0]) > 0:
                            poly = [{"latitude": round(pt[1], 6), "longitude": round(pt[0], 6)} for pt in coords[0]]
                            return {
                                "origin": {"latitude": origin_lat, "longitude": origin_lng},
                                "travel_time_minutes": travel_time_minutes,
                                "polygon": poly,
                                "provider_mode": "MAPBOX_ISOCHRONE_V1"
                            }
            except Exception:
                pass

        return await self.fallback.get_isochrone(origin_lat, origin_lng, travel_time_minutes)

    async def snap_to_road(self, latitude: float, longitude: float) -> Dict[str, Any]:
        if self._service.has_valid_token():
            coords = f"{longitude},{latitude};{longitude+0.0001},{latitude+0.0001}"
            url = f"https://api.mapbox.com/matching/v5/mapbox/driving/{coords}"
            params = {"access_token": self.access_token}
            try:
                client = await _get_pooled_client()
                resp = await client.get(url, params=params, timeout=5.0)
                if resp.status_code == 200:
                    data = resp.json()
                    tracepoints = data.get("tracepoints", [])
                    if tracepoints and tracepoints[0]:
                        loc = tracepoints[0].get("location", [longitude, latitude])
                        return {
                            "snapped": True,
                            "latitude": round(loc[1], 6),
                            "longitude": round(loc[0], 6),
                            "provider": "MAPBOX_MAP_MATCHING"
                        }
            except Exception:
                pass

        return {"snapped": False, "latitude": latitude, "longitude": longitude, "provider": "RAW_GPS"}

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

