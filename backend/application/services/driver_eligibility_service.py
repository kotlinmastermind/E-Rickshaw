"""
Driver Discovery & Eligibility Validation Service for Vasantra Mobility.
Combines H3 concentric hexagonal grid search with Redis fast telemetry,
driver status verification, active cooldown checks, and vehicle eligibility.
"""
import logging
import time
from typing import Optional, Dict, Any, List, Set
from dataclasses import dataclass

from sqlalchemy import select, and_, or_, func
from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.services.h3_geospatial_service import h3_service
from backend.application.services.live_location_service import LiveLocationService, FRESHNESS_THRESHOLD_SECONDS
from backend.infrastructure.cache.redis_client import redis_client
from backend.domain.models import User, DriverProfile, DriverAvailability, DriverVehicleAssignment, Vehicle, VehicleCategory, DriverWallet
from backend.application.services.driver_safety_gate import driver_safety_eligibility_filters

logger = logging.getLogger("backend.dispatch.eligibility")


@dataclass
class CandidateDriver:
    driver_id: str
    user_id: Optional[str]
    latitude: float
    longitude: float
    heading: Optional[float]
    speed_mps: Optional[float]
    accuracy_m: Optional[float]
    h3_cell: str
    ring_index: int
    haversine_distance_km: float
    rating_average: Optional[float]
    total_trips: int
    wallet_balance_cents: int
    vehicle_category_id: Optional[str] = None


class DriverEligibilityService:
    def __init__(self, db: Optional[AsyncSession] = None, live_loc_service: Optional[LiveLocationService] = None):
        self.db = db
        self.live_loc = live_loc_service or LiveLocationService(db=db)

    async def is_driver_eligible_for_offer(
        self,
        driver_id: str,
        ride_id: Optional[str] = None,
        max_age_seconds: int = FRESHNESS_THRESHOLD_SECONDS
    ) -> bool:
        """
        Fast Redis-based filter:
        1. Checks whether driver has an active lock (currently considering an offer).
        2. Checks whether driver is in cooldown for this specific ride.
        3. Checks whether driver's GPS telemetry is fresh (<60s).
        """
        # 1. Dispatch lock check
        is_locked = await redis_client.exists(f"dispatch:lock:{driver_id}")
        if is_locked:
            logger.debug(f"Driver {driver_id} is locked by an in-flight dispatch offer.")
            return False

        # 2. Ride cooldown check
        if ride_id:
            on_cooldown = await redis_client.exists(f"cooldown:{driver_id}:{ride_id}")
            if on_cooldown:
                logger.debug(f"Driver {driver_id} is on cooldown for ride {ride_id}.")
                return False

        # 3. Telemetry freshness check
        is_fresh = await self.live_loc.is_driver_fresh(driver_id, max_age_seconds=max_age_seconds)
        if not is_fresh:
            logger.debug(f"Driver {driver_id} GPS telemetry is stale (> {max_age_seconds}s).")
            return False

        return True

    async def _batch_filter_eligible_drivers(
        self,
        driver_ids: List[str],
        ride_id: Optional[str] = None,
        max_age_seconds: int = FRESHNESS_THRESHOLD_SECONDS,
    ) -> List[str]:
        """Batch-check dispatch lock, ride cooldown, and GPS freshness in one Redis pipeline."""
        if not driver_ids:
            return []

        async def _run_pipeline() -> List[Any]:
            async with redis_client.pipeline() as pipe:
                for d_id in driver_ids:
                    pipe.exists(f"dispatch:lock:{d_id}")
                    if ride_id:
                        pipe.exists(f"cooldown:{d_id}:{ride_id}")
                    pipe.get(f"driver:last_seen:{d_id}")
                return await pipe.execute()

        try:
            results = await _run_pipeline()
        except Exception:
            results = await _run_pipeline()

        stride = 3 if ride_id else 2
        now_epoch = time.time()
        eligible: List[str] = []
        for idx, d_id in enumerate(driver_ids):
            offset = idx * stride
            is_locked = bool(results[offset])
            if is_locked:
                continue
            if ride_id:
                on_cooldown = bool(results[offset + 1])
                if on_cooldown:
                    continue
                last_seen_raw = results[offset + 2]
            else:
                last_seen_raw = results[offset + 1]

            if not last_seen_raw:
                continue
            try:
                age_seconds = now_epoch - float(last_seen_raw)
            except (ValueError, TypeError):
                continue
            if 0 <= age_seconds <= max_age_seconds:
                eligible.append(d_id)
        return eligible

    async def discover_eligible_candidates(
        self,
        pickup_lat: float,
        pickup_lng: float,
        max_rings: int = 3,
        ride_id: Optional[str] = None,
        required_category_id: Optional[str] = None,
        required_service_area_id: Optional[str] = None,
        max_candidates: int = 20
    ) -> List[CandidateDriver]:
        """
        Discovers nearby eligible drivers using concentric H3 hexagonal rings:
        Ring 0: ~1.0 km diameter (immediate pickup zone)
        Ring 1: ~2.5 km diameter
        Ring 2: ~4.5 km diameter
        Ring 3: ~7.0 km diameter

        Progressively searches each ring until enough candidates are collected.
        """
        if not h3_service.validate_coordinates(pickup_lat, pickup_lng):
            logger.warning(f"Invalid pickup coordinates: ({pickup_lat}, {pickup_lng})")
            return []

        area_boundary = None
        if self.db and required_service_area_id:
            from backend.application.services.service_area_service import ServiceAreaService
            area_service = ServiceAreaService(self.db)
            _, service_polygon, restricted_polygons = await area_service.load_area_boundary(required_service_area_id)
            if not area_service.location_is_inside_boundary(
                pickup_lat, pickup_lng, service_polygon, restricted_polygons
            ):
                logger.warning("Dispatch pickup is outside its active service area or inside a restricted zone.")
                return []
            area_boundary = (service_polygon, restricted_polygons)

        pickup_cell = h3_service.get_h3_cell(pickup_lat, pickup_lng)
        search_rings = h3_service.get_progressive_search_rings(pickup_cell, max_rings=max_rings)

        async def _scan_rings() -> tuple[List[CandidateDriver], Set[str]]:
            collected: List[CandidateDriver] = []
            seen_ids: Set[str] = set()

            for ring_idx, ring_cells in enumerate(search_rings):
                # Fast O(1) Redis set lookup for all drivers in this ring
                driver_ids_in_ring = await self.live_loc.get_drivers_in_cells(ring_cells)
                candidate_ids_in_ring = [
                    d_id for d_id in driver_ids_in_ring if d_id not in seen_ids
                ]
                if not candidate_ids_in_ring:
                    continue

                seen_ids.update(candidate_ids_in_ring)

                # Batch-check lock, cooldown, and freshness via single Redis pipeline
                eligible_ring_ids = await self._batch_filter_eligible_drivers(
                    candidate_ids_in_ring, ride_id=ride_id
                )
                if not eligible_ring_ids:
                    continue

                # Batch retrieve database profiles and vehicle assignments if DB session is available
                db_profile_map: Dict[str, Dict[str, Any]] = {}
                if self.db:
                    if required_service_area_id:
                        from backend.application.services.service_area_service import ServiceAreaService
                        assigned_ids = await ServiceAreaService(self.db).active_driver_ids(
                            required_service_area_id, eligible_ring_ids
                        )
                        eligible_ring_ids = [driver_id for driver_id in eligible_ring_ids if driver_id in assigned_ids]
                    db_profile_map = await self._batch_fetch_driver_profiles(
                        eligible_ring_ids, required_category_id=required_category_id
                    )
                    # Keep only those approved and matching required category
                    eligible_ring_ids = [d_id for d_id in eligible_ring_ids if d_id in db_profile_map]

                if not eligible_ring_ids:
                    continue

                # Batch-fetch live locations via MGET instead of per-driver GETs
                live_locations_map = await self.live_loc.get_drivers_live_locations_batch(eligible_ring_ids)

                # Construct CandidateDriver objects
                for d_id in eligible_ring_ids:
                    loc = live_locations_map.get(d_id)
                    if not loc:
                        continue

                    lat = loc.get("latitude")
                    lng = loc.get("longitude")
                    if lat is None or lng is None:
                        continue
                    if area_boundary:
                        from backend.application.services.service_area_service import ServiceAreaService
                        if not ServiceAreaService.location_is_inside_boundary(
                            lat, lng, area_boundary[0], area_boundary[1]
                        ):
                            continue

                    h_dist = h3_service.haversine_distance_km(pickup_lat, pickup_lng, lat, lng)

                    prof = db_profile_map.get(d_id, {})
                    candidate = CandidateDriver(
                        driver_id=d_id,
                        user_id=prof.get("user_id"),
                        latitude=lat,
                        longitude=lng,
                        heading=loc.get("heading"),
                        speed_mps=loc.get("speed_mps"),
                        accuracy_m=loc.get("accuracy_m"),
                        h3_cell=loc.get("h3_cell") or h3_service.get_h3_cell(lat, lng),
                        ring_index=ring_idx,
                        haversine_distance_km=round(h_dist, 3),
                        rating_average=prof.get("rating_average"),
                        total_trips=prof.get("total_trips", 0),
                        wallet_balance_cents=prof.get("wallet_balance_cents", 0),
                        vehicle_category_id=prof.get("vehicle_category_id")
                    )
                    collected.append(candidate)

                # If we've gathered enough candidates, we don't need to expand to further outer rings
                if len(collected) >= max_candidates:
                    break

            return collected, seen_ids

        all_candidate_drivers, already_seen_driver_ids = await _scan_rings()

        # Cold-start & Redis recovery check: only rebuild if ring scan found zero drivers
        if self.db and not already_seen_driver_ids:
            rebuilt = await self.live_loc.rebuild_h3_index_from_db()
            if rebuilt > 0:
                all_candidate_drivers, _ = await _scan_rings()

        # Sort primarily by ring index, then by haversine distance
        all_candidate_drivers.sort(key=lambda c: (c.ring_index, c.haversine_distance_km))
        return all_candidate_drivers[:max_candidates]

    async def _batch_fetch_driver_profiles(
        self,
        driver_ids: List[str],
        required_category_id: Optional[str] = None
    ) -> Dict[str, Dict[str, Any]]:
        """
        Batch fetches driver status, ratings, and vehicle category from PostgreSQL.
        Guarantees O(1) query complexity regardless of how many drivers are candidate in the cell.
        """
        if not self.db or not driver_ids:
            return {}

        query = (
            select(
                DriverProfile.id,
                DriverProfile.user_id,
                DriverProfile.approval_status,
                DriverProfile.rating_average,
                DriverProfile.rating_count,
                DriverProfile.total_trips,
                func.coalesce(DriverWallet.balance_cents, 0).label("wallet_balance_cents"),
                DriverAvailability.is_online,
                DriverAvailability.is_busy,
                Vehicle.category_id.label("vehicle_category_id")
            )
            .join(User, User.id == DriverProfile.user_id)
            .outerjoin(DriverWallet, DriverWallet.driver_id == DriverProfile.id)
            .join(DriverAvailability, DriverAvailability.driver_id == DriverProfile.id)
            .outerjoin(
                DriverVehicleAssignment,
                and_(
                    DriverVehicleAssignment.driver_id == DriverProfile.id,
                    DriverVehicleAssignment.is_active.is_(True)
                )
            )
            .outerjoin(Vehicle, Vehicle.id == DriverVehicleAssignment.vehicle_id)
            .outerjoin(VehicleCategory, VehicleCategory.id == Vehicle.category_id)
            .where(
                DriverProfile.id.in_(driver_ids),
                DriverProfile.approval_status == "APPROVED",
                *driver_safety_eligibility_filters(),
                User.is_active.is_(True),
                DriverAvailability.is_online.is_(True),
                DriverAvailability.is_busy.is_(False)
            )
        )

        if required_category_id:
            query = query.where(
                Vehicle.category_id == required_category_id,
                Vehicle.category_id.is_not(None),
                Vehicle.is_active.is_(True),
                VehicleCategory.is_active.is_(True),
                DriverVehicleAssignment.is_active.is_(True)
            )
        else:
            # Discovery without category filter (e.g. customer map view): require active assigned vehicle
            query = query.where(
                Vehicle.category_id.is_not(None),
                Vehicle.is_active.is_(True),
                VehicleCategory.is_active.is_(True),
                DriverVehicleAssignment.is_active.is_(True)
            )

        res = await self.db.execute(query)
        rows = res.all()

        profile_map: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            profile_map[r.id] = {
                "user_id": r.user_id,
                "rating_average": (
                    float(r.rating_average)
                    if int(r.rating_count or 0) > 0 and r.rating_average is not None
                    else None
                ),
                "total_trips": int(r.total_trips or 0),
                "wallet_balance_cents": int(r.wallet_balance_cents or 0),
                "vehicle_category_id": r.vehicle_category_id
            }

        return profile_map
