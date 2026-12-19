"""
Valhalla adapter for OpenStreetMap road-graph routing.

This adapter deliberately requires an explicitly configured VALHALLA_BASE_URL.
It never sends two/three-wheeler requests to a car router as a fallback.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.application.services.vehicle_routing import (
    resolve_vehicle_class,
    valhalla_costing_for_vehicle,
    vehicle_max_speed_kph,
)
from backend.core.config import settings
from backend.infrastructure.http.client import get_http_client

logger = logging.getLogger("backend.integrations.maps.osm_routing")


async def _resolve_http_client():
    import inspect
    client = get_http_client()
    if inspect.isawaitable(client):
        client = await client
    return client


class ValhallaRoutingService:
    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None):
        self.base_url = (base_url if base_url is not None else settings.VALHALLA_BASE_URL or "").strip().rstrip("/")
        self.api_key = (api_key if api_key is not None else settings.VALHALLA_API_KEY or "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url)

    @staticmethod
    def _no_route(reason: str, vehicle_class: str) -> Dict[str, Any]:
        return {
            "success": False,
            "provider": "NO_ROAD_ROUTE",
            "error": reason,
            "vehicle_class": resolve_vehicle_class(vehicle_class),
            "distance_km": 0.0,
            "duration_minutes": 0.0,
            "polyline": "",
            "points": [],
            "steps": [],
            "routes": [],
            "alternatives": [],
        }

    async def get_matrix(
        self,
        sources: List[Tuple[float, float]],
        targets: List[Tuple[float, float]],
        *,
        vehicle_class: str = "e_rickshaw",
    ) -> Dict[str, Any]:
        """Calculate a row-ordered vehicle-aware Valhalla source-to-target matrix."""
        vehicle_class = resolve_vehicle_class(vehicle_class)
        if not self.is_configured:
            return {
                "success": False,
                "provider": "NO_ROAD_MATRIX",
                "vehicle_class": vehicle_class,
                "error": "OSM vehicle-aware routing is not configured.",
                "durations": [],
                "distances": [],
            }
        if not sources or not targets or len(sources) > 25 or len(targets) > 25:
            return {
                "success": False,
                "provider": "NO_ROAD_MATRIX",
                "vehicle_class": vehicle_class,
                "error": "Matrix requires 1-25 sources and 1-25 targets.",
                "durations": [],
                "distances": [],
            }

        costing = valhalla_costing_for_vehicle(vehicle_class)
        costing_options: Dict[str, Any] = {}
        if costing == "auto":
            costing_options["auto"] = {
                "width": 1.9,
                "height": 2.0,
                "length": 4.5,
                "weight": 2.0,
            }
        elif costing == "motor_scooter":
            costing_options[costing] = {"top_speed": vehicle_max_speed_kph(vehicle_class)}

        payload = {
            "sources": [{"lat": float(lat), "lon": float(lon)} for lat, lon in sources],
            "targets": [{"lat": float(lat), "lon": float(lon)} for lat, lon in targets],
            "costing": costing,
            "costing_options": costing_options,
            "units": "kilometers",
            "verbose": False,
        }
        try:
            client = await _resolve_http_client()
            headers = {"User-Agent": "VaisentraMobility/1.0"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            response = await client.post(
                f"{self.base_url}/sources_to_targets",
                json=payload,
                headers=headers,
                timeout=12.0,
            )
            if response.status_code != 200:
                return {
                    "success": False,
                    "provider": "NO_ROAD_MATRIX",
                    "vehicle_class": vehicle_class,
                    "error": "The OSM routing service could not calculate a vehicle-aware matrix.",
                    "durations": [],
                    "distances": [],
                }

            body = response.json()
            raw = body.get("sources_to_targets") if isinstance(body, dict) else None
            if not isinstance(raw, dict):
                return {
                    "success": False,
                    "provider": "NO_ROAD_MATRIX",
                    "vehicle_class": vehicle_class,
                    "error": "The OSM routing service returned an invalid matrix.",
                    "durations": [],
                    "distances": [],
                }

            durations = raw.get("durations")
            distances = raw.get("distances")
            if (
                not isinstance(durations, list)
                or not isinstance(distances, list)
                or len(durations) != len(sources)
                or len(distances) != len(sources)
                or any(not isinstance(row, list) or len(row) != len(targets) for row in durations)
                or any(not isinstance(row, list) or len(row) != len(targets) for row in distances)
            ):
                return {
                    "success": False,
                    "provider": "NO_ROAD_MATRIX",
                    "vehicle_class": vehicle_class,
                    "error": "The OSM routing service returned a malformed matrix shape.",
                    "durations": [],
                    "distances": [],
                }

            return {
                "success": True,
                "provider": f"VALHALLA_OSM_{vehicle_class.upper()}",
                "vehicle_class": vehicle_class,
                "durations": durations,
                "distances": distances,
                "units": "kilometers",
                "attribution": "© OpenStreetMap contributors",
            }
        except Exception as exc:
            logger.warning("Valhalla matrix unavailable for %s: %s", vehicle_class, exc)
            return {
                "success": False,
                "provider": "NO_ROAD_MATRIX",
                "vehicle_class": vehicle_class,
                "error": "The OSM routing matrix is temporarily unavailable.",
                "durations": [],
                "distances": [],
            }

    async def get_isochrone(
        self,
        origin: Tuple[float, float],
        *,
        travel_time_minutes: int = 15,
        vehicle_class: str = "e_rickshaw",
        polygons: bool = True,
    ) -> Dict[str, Any]:
        """Return a road-network reachability contour for the requested vehicle."""
        vehicle_class = resolve_vehicle_class(vehicle_class)
        travel_time_minutes = max(3, min(int(travel_time_minutes), 60))
        if not self.is_configured:
            return {
                "success": False,
                "provider": "NO_ROAD_ISOCHRONE",
                "vehicle_class": vehicle_class,
                "error": "OSM vehicle-aware routing is not configured.",
                "polygon": [],
                "features": [],
            }

        costing = valhalla_costing_for_vehicle(vehicle_class)
        costing_options: Dict[str, Any] = {}
        if costing == "auto":
            costing_options["auto"] = {
                "width": 1.9,
                "height": 2.0,
                "length": 4.5,
                "weight": 2.0,
            }
        elif costing == "motor_scooter":
            costing_options[costing] = {"top_speed": vehicle_max_speed_kph(vehicle_class)}

        payload = {
            "locations": [{"lat": float(origin[0]), "lon": float(origin[1])}],
            "costing": costing,
            "costing_options": costing_options,
            "contours": [{"time": float(travel_time_minutes), "color": "00aaff"}],
            "polygons": bool(polygons),
            "denoise": 0.1,
            "generalize": 25,
            "show_locations": True,
        }
        try:
            client = await _resolve_http_client()
            headers = {"User-Agent": "VaisentraMobility/1.0"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            response = await client.post(
                f"{self.base_url}/isochrone",
                json=payload,
                headers=headers,
                timeout=15.0,
            )
            if response.status_code != 200:
                return {
                    "success": False,
                    "provider": "NO_ROAD_ISOCHRONE",
                    "vehicle_class": vehicle_class,
                    "error": "The OSM router could not calculate a reachable road contour.",
                    "polygon": [],
                    "features": [],
                }

            geojson = response.json()
            features = geojson.get("features") if isinstance(geojson, dict) else None
            if not isinstance(features, list) or not features:
                return {
                    "success": False,
                    "provider": "NO_ROAD_ISOCHRONE",
                    "vehicle_class": vehicle_class,
                    "error": "The OSM router returned no reachable area.",
                    "polygon": [],
                    "features": [],
                }

            normalized_features: List[Dict[str, Any]] = []
            primary_polygon: List[Dict[str, float]] = []
            for feature in features:
                if not isinstance(feature, dict):
                    continue
                geometry = feature.get("geometry") or {}
                geometry_type = geometry.get("type")
                coordinates = geometry.get("coordinates")
                if geometry_type == "Polygon" and isinstance(coordinates, list) and coordinates:
                    polygon_groups = [coordinates]
                elif geometry_type == "MultiPolygon" and isinstance(coordinates, list):
                    polygon_groups = [
                        polygon for polygon in coordinates if isinstance(polygon, list)
                    ]
                else:
                    continue

                for rings in polygon_groups:
                    normalized_rings: List[List[Dict[str, float]]] = []
                    for ring in rings:
                        if not isinstance(ring, list):
                            continue
                        normalized = []
                        for point in ring:
                            if not isinstance(point, (list, tuple)) or len(point) < 2:
                                continue
                            try:
                                lng, lat = float(point[0]), float(point[1])
                            except (TypeError, ValueError):
                                continue
                            if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                                continue
                            normalized.append({
                                "latitude": round(lat, 6),
                                "longitude": round(lng, 6),
                            })
                        if len(normalized) >= 4:
                            normalized_rings.append(normalized)

                    if normalized_rings:
                        normalized_feature = {
                            **feature,
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [
                                    [[point["longitude"], point["latitude"]] for point in ring]
                                    for ring in normalized_rings
                                ],
                            },
                        }
                        normalized_features.append(normalized_feature)
                        if not primary_polygon:
                            primary_polygon = normalized_rings[0]

            if not normalized_features or len(primary_polygon) < 4:
                return {
                    "success": False,
                    "provider": "NO_ROAD_ISOCHRONE",
                    "vehicle_class": vehicle_class,
                    "error": "The OSM router returned no usable road contour geometry.",
                    "polygon": [],
                    "features": [],
                }

            return {
                "success": True,
                "provider": f"VALHALLA_OSM_{vehicle_class.upper()}",
                "vehicle_class": vehicle_class,
                "origin": {
                    "latitude": float(origin[0]),
                    "longitude": float(origin[1]),
                },
                "travel_time_minutes": travel_time_minutes,
                "polygon": primary_polygon,
                "features": normalized_features,
                "geojson": {
                    "type": "FeatureCollection",
                    "features": normalized_features,
                },
                "attribution": "© OpenStreetMap contributors",
                "restriction_coverage": (
                    "OSM access restrictions applied where source road data contains them."
                ),
            }
        except Exception as exc:
            logger.warning("Valhalla isochrone unavailable for %s: %s", vehicle_class, exc)
            return {
                "success": False,
                "provider": "NO_ROAD_ISOCHRONE",
                "vehicle_class": vehicle_class,
                "error": "The OSM router is temporarily unavailable.",
                "polygon": [],
                "features": [],
            }

    async def get_directions(
        self,
        coordinates: List[Tuple[float, float]],
        *,
        vehicle_class: str = "car",
        alternatives: bool = False,
        language: str = "hi-IN",
    ) -> Dict[str, Any]:
        vehicle_class = resolve_vehicle_class(vehicle_class)
        if not self.is_configured:
            return self._no_route("OSM vehicle-aware routing is not configured.", vehicle_class)
        if len(coordinates) < 2:
            return self._no_route("At least two coordinates are required.", vehicle_class)

        costing = valhalla_costing_for_vehicle(vehicle_class)
        locations = [
            {"lat": float(lat), "lon": float(lng), "type": "break"}
            for lat, lng in coordinates
        ]
        costing_options: Dict[str, Any] = {}
        if costing == "auto":
            # Default compact sedan profile; Valhalla uses these dimensions
            # together with OSM maxwidth/maxheight/access tags.
            costing_options["auto"] = {
                "width": 1.9,
                "height": 2.0,
                "length": 4.5,
                "weight": 2.0,
            }
        elif costing == "motor_scooter":
            # Valhalla supports top_speed for motor_scooter (20-120 kph).
            # It does not expose this option for its beta motorcycle profile.
            costing_options[costing] = {"top_speed": vehicle_max_speed_kph(vehicle_class)}

        payload: Dict[str, Any] = {
            "locations": locations,
            "costing": costing,
            "costing_options": costing_options,
            "units": "kilometers",
            "language": language,
            "directions_type": "instructions",
            "format": "osrm",
            "shape_format": "geojson",
            "alternates": 2 if alternatives and len(locations) == 2 else 0,
            "roundabout_exits": True,
        }
        if self.api_key:
            payload["id"] = "vaisentra-mobility"

        started = time.monotonic()
        try:
            client = await _resolve_http_client()
            headers = {"User-Agent": "VaisentraMobility/1.0"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            response = await client.post(
                f"{self.base_url}/route",
                json=payload,
                headers=headers,
                timeout=12.0,
            )
            if response.status_code != 200:
                logger.warning(
                    "Valhalla route request failed: status=%s vehicle_class=%s",
                    response.status_code,
                    vehicle_class,
                )
                return self._no_route("The OSM road router could not find a valid route for this vehicle.", vehicle_class)

            body = response.json()
            raw_routes = body.get("routes") if isinstance(body, dict) else None
            if not isinstance(raw_routes, list) or not raw_routes:
                return self._no_route("No OSM road route is available for this vehicle.", vehicle_class)

            from backend.integrations.maps.mapbox_service import MapboxService

            elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
            serialized = []
            for index, route in enumerate(raw_routes[:3]):
                if not isinstance(route, dict):
                    continue
                item = MapboxService._serialize_directions_route(
                    route,
                    provider=f"VALHALLA_OSM_{vehicle_class.upper()}",
                    route_index=index,
                    latency_ms=elapsed_ms,
                )
                if len(item.get("points") or []) >= 2:
                    item["route_label"] = (
                        "Fastest vehicle-access route" if index == 0
                        else f"Vehicle-access alternative {index}"
                    )
                    serialized.append(item)

            if not serialized:
                return self._no_route("The OSM router returned no usable road geometry.", vehicle_class)

            return {
                **serialized[0],
                "success": True,
                "routes": serialized,
                "alternatives": serialized[1:],
                "vehicle_class": vehicle_class,
                "routing_profile": costing,
                "access_restrictions_applied": True,
                "source": "OPENSTREETMAP",
                "attribution": "© OpenStreetMap contributors",
            }
        except Exception as exc:
            logger.warning("Valhalla OSM routing unavailable for %s: %s", vehicle_class, exc)
            return self._no_route("The OSM road router is temporarily unavailable.", vehicle_class)
