"""
Cascading Driver Dispatch & Timeout Engine
Implements:
- Rejection handling (manual and DISPATCH_TIMEOUT) with is_accepted=False and metadata
- Temporary Redis cooldown (cooldown:{driver_id}:{ride_id}, TTL: 60s)
- Progressive search radius expansion (5km -> 10km -> 15km -> 25km)
- Row-level locking (SELECT ... FOR UPDATE) on Ride and RideAssignment
- Server-side authoritative safety fallback via Redis key (22s TTL) and background task
- Transition to EXPIRED when all drivers/radii are exhausted + customer notification
- WebSocket dispatch events via /api/v1/ws/driver/dispatch
"""
import asyncio
import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict, Any, List

from fastapi import HTTPException, status
from sqlalchemy import select, or_, func, and_
from sqlalchemy.ext.asyncio import AsyncSession

from backend.domain.models import (
    Ride, RideAssignment, DriverProfile, DriverAvailability,
    DriverLocation, VehicleCategory, RideStatusEvent, DriverVehicleAssignment, Vehicle,
    DriverDispatchPreferences as DriverDispatchPreferencesModel,
)
from backend.infrastructure.cache.redis_client import redis_client
from backend.api.routes.ws import ws_manager
from backend.application.services.mapbox_modular_services import MapRoutingService
from backend.application.services.vehicle_routing import resolve_vehicle_class

logger = logging.getLogger("backend.dispatch.cascading")

RADIUS_TIERS: List[float] = [5.0, 10.0, 15.0, 25.0]
MAX_SEARCH_RADIUS_KM: float = 25.0
OFFER_TIMEOUT_SECONDS: int = 20
SAFETY_FALLBACK_SECONDS: int = 22
COOLDOWN_TTL_SECONDS: int = 60


@dataclass
class DriverDispatchPreferences:
    driver_id: str = ""
    minimum_fare_cents: int = 0
    maximum_pickup_distance_km: float = 25.0
    auto_accept_enabled: bool = False
    vehicle_categories_json: Optional[str] = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    dlat, dlng = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class CascadingDispatchService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _resolve_driver(self, driver_id_or_user_id: str) -> Optional[DriverProfile]:
        stmt = select(DriverProfile).where(
            or_(DriverProfile.id == driver_id_or_user_id, DriverProfile.user_id == driver_id_or_user_id)
        )
        res = await self.db.execute(stmt)
        return res.scalar_one_or_none()

    async def _driver_preferences(self, driver_id: str) -> DriverDispatchPreferences:
        return DriverDispatchPreferences(driver_id=driver_id)

    async def _latest_location(self, driver_id: str) -> Optional[DriverLocation]:
        res = await self.db.execute(
            select(DriverLocation)
            .where(DriverLocation.driver_id == driver_id)
            .order_by(DriverLocation.recorded_at.desc())
            .limit(1)
        )
        return res.scalar_one_or_none()

    # ---------------- REDIS COOLDOWN & SAFETY KEYS ----------------

    @staticmethod
    async def place_driver_on_cooldown(driver_id: str, ride_id: str, ttl_seconds: int = COOLDOWN_TTL_SECONDS) -> None:
        key = f"cooldown:{driver_id}:{ride_id}"
        await redis_client.set(key, "1", ex=ttl_seconds)
        logger.info(f"Driver {driver_id} placed on cooldown for ride {ride_id} (TTL: {ttl_seconds}s)")

    @staticmethod
    async def is_driver_on_cooldown(driver_id: str, ride_id: str) -> bool:
        key = f"cooldown:{driver_id}:{ride_id}"
        return await redis_client.exists(key)

    @staticmethod
    async def set_offer_safety_key(ride_id: str, driver_id: str, ttl_seconds: int = SAFETY_FALLBACK_SECONDS) -> None:
        key = f"dispatch:offer:{ride_id}:{driver_id}"
        await redis_client.set(key, "ACTIVE", ex=ttl_seconds)

    @staticmethod
    async def clear_offer_safety_key(ride_id: str, driver_id: str) -> None:
        key = f"dispatch:offer:{ride_id}:{driver_id}"
        await redis_client.delete(key)

    # ---------------- REJECT & CASCADE ----------------

    async def reject_offer_and_cascade(
        self,
        driver_user_id: str,
        ride_id: str,
        reason: str,
        cascade_now: bool = True
    ) -> Dict[str, Any]:
        """
        Records rejection in ride_assignments with is_accepted=False, sets Redis cooldown,
        and triggers cascading dispatch to the next eligible driver.
        """
        driver = await self._resolve_driver(driver_user_id)
        if not driver:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Driver profile not found.")

        # Row-level locking on assignment
        stmt = (
            select(RideAssignment)
            .where(
                RideAssignment.ride_id == ride_id,
                RideAssignment.driver_id == driver.id
            )
            .with_for_update()
        )
        res = await self.db.execute(stmt)
        assignment = res.scalar_one_or_none()

        now = utc_now()
        if assignment is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dispatch offer not found.")

        if assignment.status == "ACCEPTED":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This offer has already been accepted.")

        # Accept DISPATCH_TIMEOUT or manual rejection even if slightly past expires_at
        assignment.status = "REJECTED"
        assignment.is_accepted = False
        assignment.responded_at = now
        assignment.rejection_reason = reason
        assignment.metadata_json = json.dumps({
            "reason": reason,
            "responded_at": now.isoformat(),
            "actor": "DRIVER"
        })

        # Set Redis cooldown (60s), clear offer safety key & active-offer index in one batch
        offer_keys = list(dict.fromkeys([
            f"dispatch:offer:{ride_id}:{driver.id}",
            f"driver:active_offer:{driver.id}",
            f"driver:active_offer:{driver_user_id}",
            f"driver:active_offer:{driver.user_id}",
        ]))
        try:
            async with redis_client.pipeline() as pipe:
                pipe.set(f"cooldown:{driver.id}:{ride_id}", "1", ex=COOLDOWN_TTL_SECONDS)
                pipe.delete(*offer_keys)
                await pipe.execute()
        except Exception:
            await self.place_driver_on_cooldown(driver.id, ride_id, COOLDOWN_TTL_SECONDS)
            await self.clear_offer_safety_key(ride_id, driver.id)

        await self.db.commit()

        # Trigger immediate cascading re-queue
        if cascade_now:
            try:
                # If we're inside a request context, spawn background cascade
                asyncio.create_task(self._background_cascade(ride_id))
            except RuntimeError:
                # Direct cascade if event loop is synchronous/testing
                await self.dispatch_next_available_driver(ride_id)

        return {
            "ride_id": ride_id,
            "status": "REJECTED",
            "message": "Offer declined. Cascading dispatch to next eligible chauffeur."
        }

    async def _background_cascade(self, ride_id: str) -> None:
        """Helper to run cascading dispatch in an isolated async session."""
        try:
            from backend.infrastructure.database.session import async_session_maker
            async with async_session_maker() as session:
                service = CascadingDispatchService(session)
                await service.dispatch_next_available_driver(ride_id)
        except Exception as e:
            logger.error(f"Background cascading dispatch failed for ride {ride_id}: {e}", exc_info=True)

    # ---------------- CASCADING ENGINE ----------------

    async def dispatch_next_available_driver(
        self,
        ride_id: str,
        current_radius_km: float = 5.0
    ) -> Optional[RideAssignment]:
        """
        Cascading Dispatch Engine:
        Delegates to the modern H3 SmartDispatchService while preserving backward-compatible signature.
        """
        from backend.application.services.smart_dispatch_service import SmartDispatchService
        max_rings = max(2, min(5, int(current_radius_km / 2.5)))
        smart_assignment = await SmartDispatchService(self.db).search_and_dispatch(
            ride_id=ride_id,
            max_rings=max_rings
        )
        if smart_assignment is not None:
            return smart_assignment

        # Fallback to legacy loop only if smart dispatch returned None and ride remains REQUESTED
        ride_stmt = select(Ride).where(Ride.id == ride_id).with_for_update()
        ride_res = await self.db.execute(ride_stmt)
        ride = ride_res.scalar_one_or_none()

        if ride is None:
            logger.warning(f"Ride {ride_id} not found during cascading dispatch.")
            return None

        if ride.status != "REQUESTED" or ride.assigned_driver_id is not None:
            logger.info(f"Ride {ride_id} status is {ride.status} (assigned={ride.assigned_driver_id}). Skipping cascade.")
            return None

        if not ride.service_area_id:
            logger.error("Cascading fallback blocked: ride has no persisted service area.")
            return None
        from backend.application.services.service_area_service import ServiceAreaService
        area_service = ServiceAreaService(self.db)
        resolved_area = await area_service.resolve_route(
            ride.pickup_latitude, ride.pickup_longitude,
            ride.destination_latitude, ride.destination_longitude,
        )
        if resolved_area.id != ride.service_area_id:
            logger.error("Cascading fallback blocked: ride service area no longer matches its route.")
            return None
        _, service_polygon, restricted_polygons = await area_service.load_area_boundary(ride.service_area_id)

        now = utc_now()

        # Check if an active offer already exists for this ride
        active_stmt = select(RideAssignment).where(
            RideAssignment.ride_id == ride_id,
            RideAssignment.status == "OFFERED",
            RideAssignment.expires_at > now
        )
        active_res = await self.db.execute(active_stmt)
        if active_res.scalar_one_or_none():
            logger.info(f"Ride {ride_id} already has an active offer in flight.")
            return None

        # Prior drivers who already received an assignment for this ride
        prior_stmt = select(RideAssignment.driver_id).where(RideAssignment.ride_id == ride_id)
        prior_res = await self.db.execute(prior_stmt)
        prior_driver_ids = set(prior_res.scalars().all())

        # Query all online, approved, and unengaged drivers
        avail_stmt = (
            select(DriverProfile, DriverAvailability)
            .join(DriverAvailability, DriverAvailability.driver_id == DriverProfile.id)
            .where(
                DriverProfile.approval_status == "APPROVED",
                DriverAvailability.is_online.is_(True),
                DriverAvailability.is_busy.is_(False)
            )
        )
        avail_res = await self.db.execute(avail_stmt)
        available_drivers = avail_res.all()
        assigned_driver_ids = await area_service.active_driver_ids(
            ride.service_area_id, [driver.id for driver, _ in available_drivers]
        )
        available_drivers = [
            (driver, availability) for driver, availability in available_drivers
            if driver.id in assigned_driver_ids
        ]

        fare_cents = ride.final_fare_cents if ride.final_fare_cents is not None else ride.estimated_fare_cents
        from backend.application.services.commission_service import CommissionService
        commission_estimate = await CommissionService.estimate_for_ride(self.db, ride)

        # Batch-load all candidate metadata once before iterating radius tiers (PERF-010)
        candidate_driver_ids = [
            d.id for d, _ in available_drivers if d.id not in prior_driver_ids
        ]
        cooldown_driver_ids: set[str] = set()
        if candidate_driver_ids:
            try:
                async with redis_client.pipeline() as pipe:
                    for d_id in candidate_driver_ids:
                        pipe.exists(f"cooldown:{d_id}:{ride_id}")
                    cooldown_flags = await pipe.execute()
                cooldown_driver_ids = {
                    d_id for d_id, flag in zip(candidate_driver_ids, cooldown_flags) if flag
                }
            except Exception:
                for d_id in candidate_driver_ids:
                    if await self.is_driver_on_cooldown(d_id, ride_id):
                        cooldown_driver_ids.add(d_id)

        eligible_driver_ids = [
            d_id for d_id in candidate_driver_ids if d_id not in cooldown_driver_ids
        ]

        matching_vehicles_by_driver: Dict[str, Vehicle] = {}
        prefs_by_driver: Dict[str, DriverDispatchPreferences] = {}
        latest_locs_by_driver: Dict[str, DriverLocation] = {}

        ride_category = (
            await self.db.execute(
                select(VehicleCategory).where(VehicleCategory.id == ride.vehicle_category_id)
            )
        ).scalar_one_or_none()
        ride_category_code = ride_category.code if ride_category else None
        ride_category_name = ride_category.name if ride_category else "Vehicle category"
        vehicle_class = resolve_vehicle_class(
            f"{ride_category.code} {ride_category.name}" if ride_category else "e_rickshaw"
        )
        expected_route_provider = f"VALHALLA_OSM_{vehicle_class.upper()}"
        route_cache: Dict[str, Optional[tuple[float, float]]] = {}
        routing_unavailable = False

        if eligible_driver_ids:
            veh_rows = (
                await self.db.execute(
                    select(DriverVehicleAssignment.driver_id, Vehicle)
                    .join(Vehicle, DriverVehicleAssignment.vehicle_id == Vehicle.id)
                    .where(
                        DriverVehicleAssignment.driver_id.in_(eligible_driver_ids),
                        DriverVehicleAssignment.is_active.is_(True),
                        Vehicle.is_active.is_(True),
                        Vehicle.category_id == ride.vehicle_category_id,
                    )
                )
            ).all()
            for d_id, veh in veh_rows:
                matching_vehicles_by_driver.setdefault(d_id, veh)

            pref_rows = (
                await self.db.execute(
                    select(DriverDispatchPreferencesModel).where(
                        DriverDispatchPreferencesModel.driver_id.in_(eligible_driver_ids)
                    )
                )
            ).scalars().all()
            for p in pref_rows:
                if p.driver_id:
                    prefs_by_driver[p.driver_id] = DriverDispatchPreferences(
                        driver_id=p.driver_id,
                        minimum_fare_cents=int(p.minimum_fare_cents or 0),
                        maximum_pickup_distance_km=float(p.maximum_pickup_distance_km or 25.0),
                        vehicle_categories_json=p.vehicle_categories_json,
                    )

            latest_loc_sq = (
                select(
                    DriverLocation.driver_id,
                    func.max(DriverLocation.recorded_at).label("max_recorded_at"),
                )
                .where(DriverLocation.driver_id.in_(eligible_driver_ids))
                .group_by(DriverLocation.driver_id)
                .subquery()
            )
            loc_rows = (
                await self.db.execute(
                    select(DriverLocation)
                    .join(
                        latest_loc_sq,
                        and_(
                            DriverLocation.driver_id == latest_loc_sq.c.driver_id,
                            DriverLocation.recorded_at == latest_loc_sq.c.max_recorded_at,
                        ),
                    )
                    .order_by(DriverLocation.id.desc())
                )
            ).scalars().all()
            for loc in loc_rows:
                latest_locs_by_driver.setdefault(loc.driver_id, loc)

        # Progressive radius expansion
        radii_to_check = [r for r in RADIUS_TIERS if r >= current_radius_km]
        if not radii_to_check:
            radii_to_check = [MAX_SEARCH_RADIUS_KM]

        for search_radius in radii_to_check:
            ranked_candidates = []
            for candidate_driver, candidate_avail in available_drivers:
                # 1. Exclude prior assignees & cooldown drivers
                if candidate_driver.id in prior_driver_ids or candidate_driver.id in cooldown_driver_ids:
                    continue

                # 2. Require an active vehicle matching the ride category.
                if candidate_driver.id not in matching_vehicles_by_driver:
                    continue

                # 3. Check driver preferences
                pref = prefs_by_driver.get(
                    candidate_driver.id, DriverDispatchPreferences(driver_id=candidate_driver.id)
                )
                if fare_cents is not None and fare_cents < pref.minimum_fare_cents:
                    continue

                candidate_categories = json.loads(pref.vehicle_categories_json or "[]")
                if candidate_categories and ride.vehicle_category_id not in candidate_categories:
                    if ride_category_code not in candidate_categories:
                        continue

                # 4. Require fresh GPS and a point inside the ride area, outside restrictions.
                loc = latest_locs_by_driver.get(candidate_driver.id)
                if not loc or not loc.recorded_at:
                    continue
                loc_at = loc.recorded_at if loc.recorded_at.tzinfo else loc.recorded_at.replace(tzinfo=timezone.utc)
                if loc_at < now - timedelta(seconds=60):
                    continue
                if not area_service.location_is_inside_boundary(
                    loc.latitude, loc.longitude, service_polygon, restricted_polygons
                ):
                    continue
                candidate_dist: Optional[float] = None
                if ride.pickup_latitude is not None and ride.pickup_longitude is not None:
                    candidate_dist = distance_km(
                        loc.latitude, loc.longitude,
                        ride.pickup_latitude, ride.pickup_longitude
                    )

                if candidate_dist is not None:
                    if candidate_dist > pref.maximum_pickup_distance_km:
                        continue
                    if candidate_dist > search_radius:
                        continue

                ranked_candidates.append((candidate_driver, candidate_dist, loc))

            if ranked_candidates:
                # Re-rank only after a real road route is confirmed for the booked vehicle.
                semaphore = asyncio.Semaphore(5)

                async def _vehicle_road_eta(
                    candidate_driver: DriverProfile,
                    candidate_location: DriverLocation,
                ) -> Optional[tuple[float, float]]:
                    cached = route_cache.get(candidate_driver.id, "missing")
                    if cached != "missing":
                        return cached
                    async with semaphore:
                        try:
                            route = await MapRoutingService().calculate_route(
                                origin=(candidate_location.latitude, candidate_location.longitude),
                                destination=(ride.pickup_latitude, ride.pickup_longitude),
                                alternatives=False,
                                allow_estimated_fallback=False,
                                vehicle_class=vehicle_class,
                            )
                        except Exception as route_error:
                            logger.warning(
                                "Cascading dispatch route failed for driver=%s vehicle=%s: %s",
                                candidate_driver.id,
                                vehicle_class,
                                route_error,
                            )
                            route_cache[candidate_driver.id] = None
                            return None

                    points = route.get("points") if isinstance(route, dict) else None
                    valid = (
                        isinstance(route, dict)
                        and route.get("success") is True
                        and route.get("provider") == expected_route_provider
                        and isinstance(points, list)
                        and len(points) >= 2
                    )
                    if not valid:
                        route_cache[candidate_driver.id] = None
                        return None

                    distance_value = float(route.get("distance_km") or 0.0)
                    duration_value = float(route.get("duration_minutes") or 0.0)
                    if distance_value <= 0 or duration_value <= 0:
                        route_cache[candidate_driver.id] = None
                        return None
                    route_cache[candidate_driver.id] = (distance_value, duration_value)
                    return distance_value, duration_value

                road_results = await asyncio.gather(*[
                    _vehicle_road_eta(driver, location)
                    for driver, _, location in ranked_candidates
                ])
                road_routed_candidates = [
                    (driver, road_result[0], road_result[1])
                    for (driver, _, _), road_result in zip(ranked_candidates, road_results)
                    if road_result is not None
                ]
                if not road_routed_candidates:
                    routing_unavailable = True
                    logger.warning(
                        "Cascading dispatch found %s eligible candidates, but no %s vehicle-aware road route was available for ride %s.",
                        len(ranked_candidates),
                        vehicle_class,
                        ride.id,
                    )
                    continue

                # Enforce configured pickup range against actual road distance,
                # not only the straight-line prefilter.
                verified_candidates = []
                for driver, road_distance_km, road_duration_minutes in road_routed_candidates:
                    driver_pref = prefs_by_driver.get(
                        driver.id,
                        DriverDispatchPreferences(driver_id=driver.id),
                    )
                    if road_distance_km > driver_pref.maximum_pickup_distance_km:
                        continue
                    if road_distance_km > search_radius:
                        continue
                    verified_candidates.append(
                        (driver, road_distance_km, road_duration_minutes)
                    )
                if not verified_candidates:
                    continue

                verified_candidates.sort(key=lambda item: (item[2], item[1]))
                selected_driver, selected_dist, selected_duration = verified_candidates[0]

                # Create assignment
                escalation = len(prior_driver_ids)
                new_assignment = RideAssignment(
                    ride_id=ride.id,
                    driver_id=selected_driver.id,
                    status="OFFERED",
                    is_accepted=None,
                    offered_at=now,
                    expires_at=now + timedelta(seconds=OFFER_TIMEOUT_SECONDS),
                    escalation_level=escalation
                )
                self.db.add(new_assignment)
                await self.db.commit()
                await self.db.refresh(new_assignment)

                # Set Redis safety fallback key (22s TTL) and driver active-offer index in one pipeline
                try:
                    async with redis_client.pipeline() as pipe:
                        pipe.set(f"dispatch:offer:{ride.id}:{selected_driver.id}", "ACTIVE", ex=SAFETY_FALLBACK_SECONDS)
                        pipe.set(f"driver:active_offer:{selected_driver.id}", ride.id, ex=SAFETY_FALLBACK_SECONDS)
                        if selected_driver.user_id:
                            pipe.set(f"driver:active_offer:{selected_driver.user_id}", ride.id, ex=SAFETY_FALLBACK_SECONDS)
                        await pipe.execute()
                except Exception:
                    await self.set_offer_safety_key(ride.id, selected_driver.id, SAFETY_FALLBACK_SECONDS)

                # Schedule server-authoritative safety fallback
                try:
                    asyncio.create_task(
                        self.run_offer_safety_fallback(ride.id, selected_driver.id, delay_seconds=SAFETY_FALLBACK_SECONDS)
                    )
                except RuntimeError:
                    pass

                pickup_eta = max(1, round(selected_duration))
                trip_eta = round(ride.estimated_duration_minutes) if ride.estimated_duration_minutes else max(2, round((ride.estimated_distance_km / 22.0) * 60))
                # Dispatch instant WebSocket event (Redis Pub/Sub multi-worker + local fallback)
                offer_payload = {
                    "event": "DISPATCH_OFFER",
                    "ride_id": ride.id,
                    "vehicle_category": ride_category_name,
                    "pickup_address": ride.pickup_address,
                    "destination_address": ride.destination_address,
                    "estimated_fare_cents": fare_cents,
                    **commission_estimate,
                    "pickup_distance_km": round(selected_dist, 1) if selected_dist is not None else None,
                    "pickup_duration_minutes": pickup_eta,
                    "pickup_eta_provider": expected_route_provider,
                    "vehicle_class": vehicle_class,
                    "estimated_trip_distance_km": ride.estimated_distance_km,
                    "trip_duration_minutes": trip_eta,
                    "timeout_seconds": OFFER_TIMEOUT_SECONDS,
                    "expires_at": new_assignment.expires_at.isoformat() if new_assignment.expires_at else None
                }
                try:
                    await redis_client.publish(f"driver:dispatch:{selected_driver.id}", offer_payload)
                    await redis_client.publish(f"driver:dispatch:{selected_driver.user_id}", offer_payload)
                except Exception as pub_err:
                    logger.warning(f"Failed to publish offer to Redis PubSub for driver {selected_driver.id}: {pub_err}")

                await ws_manager.dispatch_to_driver(selected_driver.user_id, offer_payload)
                await ws_manager.dispatch_to_driver(selected_driver.id, offer_payload)

                logger.info(
                    f"Cascading dispatch matched Driver {selected_driver.id} for Ride {ride.id} "
                    f"at radius {search_radius}km (offer expires in {OFFER_TIMEOUT_SECONDS}s)"
                )
                return new_assignment

        # Routing dependency outage is not the same as a lack of eligible drivers.
        # Keep REQUESTED rides queued so dispatch can retry when Valhalla recovers.
        if routing_unavailable:
            logger.warning(
                "Cascading dispatch left ride %s REQUESTED because %s road routing was unavailable.",
                ride.id,
                vehicle_class,
            )
            return None

        # All radii and retry attempts exhausted -> Transition to EXPIRED
        logger.warning(f"All radii and drivers exhausted for Ride {ride.id}. Transitioning to EXPIRED.")
        ride.status = "EXPIRED"

        event = RideStatusEvent(
            ride_id=ride.id,
            previous_status="REQUESTED",
            new_status="EXPIRED",
            trigger_actor="SYSTEM",
            notes="Cascading dispatch exhausted all available chauffeurs and search radius limits."
        )
        self.db.add(event)
        await self.db.commit()

        # Notify customer via WebSocket
        customer_payload = {
            "event": "RIDE_EXPIRED",
            "ride_id": ride.id,
            "status": "EXPIRED",
            "message": "We could not find an available chauffeur within the service area. Please try again."
        }
        await ws_manager.broadcast_ride_update(ride.id, customer_payload)

        return None

    # ---------------- SERVER-SIDE SAFETY FALLBACK ----------------

    @classmethod
    async def run_offer_safety_fallback(
        cls,
        ride_id: str,
        driver_id: str,
        delay_seconds: int = SAFETY_FALLBACK_SECONDS
    ) -> None:
        """
        Authoritative server-side safety fallback for dropped connections or killed apps:
        Waits 22 seconds, verifies if the assignment is still in OFFERED status, and forcefully
        expires it with DISPATCH_TIMEOUT, placing the driver on cooldown and re-queuing the ride.
        """
        await asyncio.sleep(delay_seconds)
        try:
            from backend.infrastructure.database.session import async_session_maker
            async with async_session_maker() as session:
                service = cls(session)
                stmt = (
                    select(RideAssignment)
                    .where(
                        RideAssignment.ride_id == ride_id,
                        RideAssignment.driver_id == driver_id
                    )
                    .with_for_update()
                )
                res = await session.execute(stmt)
                assignment = res.scalar_one_or_none()

                if assignment and assignment.status == "OFFERED":
                    now = utc_now()
                    assignment.status = "EXPIRED"
                    assignment.is_accepted = False
                    assignment.responded_at = now
                    assignment.rejection_reason = "DISPATCH_TIMEOUT"
                    assignment.metadata_json = json.dumps({
                        "reason": "DISPATCH_TIMEOUT",
                        "server_safety_fallback": True,
                        "expired_at": now.isoformat()
                    })

                    # Place driver on 60s cooldown
                    await cls.place_driver_on_cooldown(driver_id, ride_id, COOLDOWN_TTL_SECONDS)
                    await cls.clear_offer_safety_key(ride_id, driver_id)
                    try:
                        await redis_client.delete(f"driver:active_offer:{driver_id}")
                    except Exception:
                        pass
                    await session.commit()

                    logger.info(
                        f"Server safety fallback forcefully expired offer {assignment.id} "
                        f"(Ride {ride_id}, Driver {driver_id}) and triggered cascade."
                    )
                    # Cascade to next driver
                    await service.dispatch_next_available_driver(ride_id)
        except Exception as e:
            logger.error(f"Error in safety fallback for ride {ride_id}, driver {driver_id}: {e}", exc_info=True)

