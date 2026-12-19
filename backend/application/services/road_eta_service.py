"""
Road-Based Distance & ETA Computation Service for Vaisentra Mobility.
Uses the same OSM Valhalla vehicle-costing profile as fare quotes and turn-by-turn routing.
When the router is unavailable, it may return an explicitly labelled ETA-only estimate
without route geometry; results are cached in Redis with a short TTL.
"""
import asyncio
import logging
from typing import Dict, Any, List, Optional

from backend.application.services.vehicle_routing import resolve_vehicle_class
from backend.integrations.maps.osm_routing_service import ValhallaRoutingService
from backend.infrastructure.cache.redis_client import redis_client

logger = logging.getLogger("backend.dispatch.road_eta")

ETA_CACHE_TTL_SECONDS: int = 45  # 45 seconds TTL for road ETA calculations


class RoadETAService:
    def __init__(self, routing_service: Optional[ValhallaRoutingService] = None):
        self.routing_service = routing_service or ValhallaRoutingService()

    @staticmethod
    def _generate_cache_key(
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
        vehicle_class: str = "e_rickshaw",
    ) -> str:
        """
        Quantizes coordinates to 3 decimal places (~110 meters) to enable
        effective cache hits for nearby vehicles heading to the same pickup spot.
        """
        o_lat_q = round(origin_lat, 3)
        o_lng_q = round(origin_lng, 3)
        d_lat_q = round(dest_lat, 3)
        d_lng_q = round(dest_lng, 3)
        return f"road_eta:{vehicle_class}:{o_lat_q}_{o_lng_q}:{d_lat_q}_{d_lng_q}"

    async def compute_pickup_eta(
        self,
        driver_lat: float,
        driver_lng: float,
        pickup_lat: float,
        pickup_lng: float,
        vehicle_class: str = "e_rickshaw",
    ) -> Dict[str, Any]:
        """
        Calculates road network distance and travel time from driver to pickup.
        Checks Redis cache first. If cache miss, requests road geometry from routing provider.
        """
        vehicle_class = resolve_vehicle_class(vehicle_class)
        cache_key = self._generate_cache_key(
            driver_lat, driver_lng, pickup_lat, pickup_lng, vehicle_class
        )
        cached_result = await redis_client.get_json(cache_key)
        if cached_result and isinstance(cached_result, dict):
            return cached_result

        # Request ETA from the same vehicle-access road graph used by fares,
        # booking persistence and turn-by-turn navigation.
        try:
            route_res = await self.routing_service.get_directions(
                coordinates=[(driver_lat, driver_lng), (pickup_lat, pickup_lng)],
                vehicle_class=vehicle_class,
                alternatives=False,
            )
            expected_provider = f"VALHALLA_OSM_{vehicle_class.upper()}"
            points = route_res.get("points") if isinstance(route_res, dict) else None
            is_routed = (
                isinstance(route_res, dict)
                and route_res.get("success") is True
                and route_res.get("provider") == expected_provider
                and isinstance(points, list)
                and len(points) >= 2
            )
            if is_routed:
                dist_km = float(route_res.get("distance_km") or 0.0)
                dur_min = float(route_res.get("duration_minutes") or 0.0)
                provider = expected_provider
            else:
                raise RuntimeError("Vehicle-aware road routing did not return verified geometry.")
        except Exception as err:
            logger.warning(
                "Vehicle-aware OSM ETA unavailable for profile=%s: %s",
                vehicle_class,
                err,
            )
            # This is an ETA-only estimate. It never returns road geometry and is
            # explicitly marked approximate so it cannot be reused as navigation.
            from backend.application.services.h3_geospatial_service import h3_service
            direct_km = h3_service.haversine_distance_km(
                driver_lat, driver_lng, pickup_lat, pickup_lng
            )
            speed_kmh = 35.0 if vehicle_class == "e_rickshaw" else 45.0 if vehicle_class == "two_wheeler" else 25.0
            dist_km = round(max(direct_km * 1.3, 0.4), 2)
            dur_min = round(max((dist_km / speed_kmh) * 60.0, 2.0), 1)
            provider = "LOCAL_CALIBRATED_FALLBACK"
            is_routed = False

        result = {
            "distance_km": dist_km,
            "duration_minutes": dur_min,
            "duration_seconds": int(dur_min * 60),
            "provider": provider,
            "vehicle_class": vehicle_class,
            "is_road_network_routed": is_routed,
            "is_approximate_fallback": not is_routed
        }

        # Cache in Redis with short TTL
        await redis_client.set_json(cache_key, result, ex=ETA_CACHE_TTL_SECONDS)
        return result

    async def batch_compute_candidates_eta(
        self,
        pickup_lat: float,
        pickup_lng: float,
        candidates: List[Any],
        max_concurrent: int = 5,
        vehicle_class: str = "e_rickshaw",
    ) -> List[Any]:
        """
        Concurrently computes road ETAs for a list of candidate drivers.
        Attaches road_distance_km, road_eta_minutes, road_eta_seconds, and eta_provider to each candidate.
        """
        if not candidates:
            return []

        semaphore = asyncio.Semaphore(max_concurrent)

        async def _enrich_candidate(candidate: Any) -> Any:
            lat = getattr(candidate, "latitude", None)
            lng = getattr(candidate, "longitude", None)
            if lat is None or lng is None:
                logger.warning(
                    "Skipping dispatch ETA candidate with missing coordinates driver=%s",
                    getattr(candidate, "driver_id", "unknown"),
                )
                return None

            async with semaphore:
                eta_info = await self.compute_pickup_eta(
                    driver_lat=lat,
                    driver_lng=lng,
                    pickup_lat=pickup_lat,
                    pickup_lng=pickup_lng,
                    vehicle_class=vehicle_class,
                )

            if not eta_info.get("is_road_network_routed"):
                # Dispatch ranking must not promote an ETA-only approximation to
                # a verified road distance. Keep the driver out of this batch until
                # the correct vehicle profile can produce an actual road route.
                logger.warning(
                    "Skipping driver from vehicle-aware dispatch ETA batch; no road route profile=%s driver=%s",
                    vehicle_class,
                    getattr(candidate, "driver_id", "unknown"),
                )
                return None

            setattr(candidate, "road_distance_km", eta_info["distance_km"])
            setattr(candidate, "road_eta_minutes", eta_info["duration_minutes"])
            setattr(candidate, "road_eta_seconds", eta_info["duration_seconds"])
            setattr(candidate, "eta_provider", eta_info["provider"])
            return candidate

        enriched = await asyncio.gather(*[_enrich_candidate(c) for c in candidates])
        return [candidate for candidate in enriched if candidate is not None]


road_eta_service = RoadETAService()
