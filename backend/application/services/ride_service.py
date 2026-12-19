import asyncio
import json
import logging
import math
import os
import uuid
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List, Tuple, Set
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, or_
from sqlalchemy.orm import joinedload
from fastapi import HTTPException, status
from backend.domain.models import (
    Ride, RideStatusEvent, RideAssignment, FareEstimate, FarePriceLock, FareRule, VehicleCategory,
    CustomerProfile, DriverProfile, DriverAvailability, DriverLocation,
    Payment, DriverRating, DriverWallet, DriverLedgerEntry
)
from backend.infrastructure.cache.redis_client import redis_client
from backend.domain.state_machine.ride_state_machine import (
    RideStateMachine, RideStatus, ActorRole, ACTIVE_RIDE_STATUSES
)
from backend.infrastructure.security.crypto import generate_secure_otp, verify_otp_constant_time
from backend.integrations.notifications.provider import get_notification_provider
from backend.application.services.promo_pass_service import PromoPassService

logger = logging.getLogger("backend.rides")

_ACTIVE_DISPATCH_TASKS: Set[asyncio.Task] = set()


class RideService:
    ROUTE_ESTIMATE_COORDINATE_TOLERANCE_KM = 0.1
    PRICE_LOCK_COORDINATE_TOLERANCE_KM = 2.0
    OTP_GPS_MAX_AGE_SECONDS = 45
    OTP_PICKUP_RADIUS_METERS = 150.0
    MIN_DEPARTURE_DISPLACEMENT_METERS = 50.0

    def __init__(self, db: AsyncSession):
        self.db = db
        self.notifier = get_notification_provider()

    @staticmethod
    def _coordinate_distance_km(
        latitude_a: float,
        longitude_a: float,
        latitude_b: float,
        longitude_b: float,
    ) -> float:
        """Return great-circle distance between two WGS84 coordinate pairs."""
        import math

        lat_a, lon_a, lat_b, lon_b = map(
            math.radians,
            (latitude_a, longitude_a, latitude_b, longitude_b),
        )
        delta_lat = lat_b - lat_a
        delta_lon = lon_b - lon_a
        haversine = (
            math.sin(delta_lat / 2) ** 2
            + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
        )
        haversine = min(1.0, max(0.0, haversine))
        return 6371.0 * 2 * math.atan2(math.sqrt(haversine), math.sqrt(1 - haversine))

    @classmethod
    def _validate_estimate_route_coordinates(
        cls,
        estimate: FareEstimate,
        pickup_latitude: Optional[float],
        pickup_longitude: Optional[float],
        destination_latitude: Optional[float],
        destination_longitude: Optional[float],
    ) -> None:
        supplied = (
            pickup_latitude,
            pickup_longitude,
            destination_latitude,
            destination_longitude,
        )
        if not any(value is not None for value in supplied):
            return
        if any(value is None for value in supplied):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Pickup and destination coordinates must be supplied together when booking with a fare estimate.",
            )

        for label, requested_lat, requested_lng, estimated_lat, estimated_lng in (
            ("Pickup", pickup_latitude, pickup_longitude, estimate.pickup_latitude, estimate.pickup_longitude),
            ("Destination", destination_latitude, destination_longitude, estimate.destination_latitude, estimate.destination_longitude),
        ):
            deviation_km = cls._coordinate_distance_km(
                requested_lat, requested_lng, estimated_lat, estimated_lng
            )
            if deviation_km > cls.ROUTE_ESTIMATE_COORDINATE_TOLERANCE_KM:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"{label} location no longer matches the fare estimate "
                        f"({deviation_km * 1000:.0f}m deviation). Recalculate the fare before booking."
                    ),
                )

    async def create_ride_request(
        self,
        customer_user_id: str,
        estimate_id: Optional[str] = None,
        category_id: Optional[str] = None,
        pickup_address: str = "Current Location Pickup",
        destination_address: str = "Destination",
        pickup_latitude: Optional[float] = None,
        pickup_longitude: Optional[float] = None,
        destination_latitude: Optional[float] = None,
        destination_longitude: Optional[float] = None,
        payment_method: str = "UPI",
        is_scheduled: bool = False,
        scheduled_pickup_time: Optional[datetime] = None,
        promo_code: Optional[str] = None,
        booking_for_self: bool = True,
        passenger_name: Optional[str] = None,
        passenger_phone: Optional[str] = None,
        booking_mode: str = "STANDARD",
        business_cost_center: Optional[str] = None,
        stops: Optional[List[Dict[str, Any]]] = None,
        selected_route_index: int = 0,
        booking_idempotency_key: Optional[str] = None,
        booking_request_hash: Optional[str] = None
    ) -> Dict[str, Any]:
        if selected_route_index < 0 or selected_route_index > 2:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="selected_route_index must be between 0 and 2.",
            )
        # Fetch customer profile
        stmt = select(CustomerProfile).where(CustomerProfile.user_id == customer_user_id)
        res = await self.db.execute(stmt)
        customer = res.scalar_one_or_none()
        if not customer:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer profile not found.")

        # 1. Mandatory Vehicle Category validation
        clean_cat_id = str(category_id).strip() if category_id and str(category_id).strip() else None
        if not clean_cat_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Vehicle category_id is mandatory. Please select a valid active vehicle category."
            )

        stmt_cat = select(VehicleCategory).where(
            or_(VehicleCategory.id == clean_cat_id, VehicleCategory.code == clean_cat_id)
        )
        cat = (await self.db.execute(stmt_cat)).scalars().first()
        if not cat:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Vehicle category '{clean_cat_id}' not found."
            )
        if not cat.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Vehicle category '{cat.name}' is currently inactive."
            )

        # 2. Fetch fare estimate snapshot or price lock if provided
        estimate = None
        matched_price_lock = None
        if estimate_id:
            stmt_est = select(FareEstimate).where(FareEstimate.id == estimate_id)
            res_est = await self.db.execute(stmt_est)
            candidate_est = res_est.scalar_one_or_none()
            if candidate_est:
                if candidate_est.category_id != cat.id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Vehicle category mismatch: Estimate belongs to category '{candidate_est.category_id}' but ride requested '{cat.name}'."
                    )
                self._validate_estimate_route_coordinates(
                    candidate_est,
                    pickup_latitude,
                    pickup_longitude,
                    destination_latitude,
                    destination_longitude,
                )
                estimate = candidate_est
            else:
                # Check persisted 24h price lock with row-level lock to prevent concurrent double-booking
                stmt_lock = select(FarePriceLock).where(FarePriceLock.id == estimate_id).with_for_update()
                candidate_lock = (await self.db.execute(stmt_lock)).scalar_one_or_none()
                if candidate_lock:
                    if candidate_lock.customer_id and candidate_lock.customer_id != customer.id:
                        raise HTTPException(
                            status_code=status.HTTP_403_FORBIDDEN,
                            detail="Price lock belongs to another customer account and cannot be used."
                        )
                    if candidate_lock.category_id != cat.id:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Vehicle category mismatch: Price lock belongs to category '{candidate_lock.category_id}' but ride requested '{cat.name}'."
                        )
                    if candidate_lock.status != "ACTIVE":
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"Price lock '{candidate_lock.id}' cannot be used because its status is '{candidate_lock.status}'."
                        )
                    lock_exp = candidate_lock.expires_at if candidate_lock.expires_at.tzinfo else candidate_lock.expires_at.replace(tzinfo=timezone.utc)
                    if datetime.now(timezone.utc) > lock_exp:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Price lock has expired. Please recalculate fare."
                        )

                    # Bind both route endpoints to the stored price lock. A pickup-only
                    # check allowed a changed destination to reuse an unrelated fare.
                    supplied_coordinates = (
                        pickup_latitude, pickup_longitude,
                        destination_latitude, destination_longitude,
                    )
                    if any(value is not None for value in supplied_coordinates) and any(
                        value is None for value in supplied_coordinates
                    ):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Pickup and destination coordinates must be supplied together when booking with a price lock.",
                        )
                    for label, requested_lat, requested_lng, locked_lat, locked_lng in (
                        ("Pickup", pickup_latitude, pickup_longitude, candidate_lock.pickup_latitude, candidate_lock.pickup_longitude),
                        ("Destination", destination_latitude, destination_longitude, candidate_lock.destination_latitude, candidate_lock.destination_longitude),
                    ):
                        if requested_lat is None or requested_lng is None:
                            continue
                        deviation_km = self._coordinate_distance_km(
                            requested_lat, requested_lng, locked_lat, locked_lng
                        )
                        if deviation_km > self.PRICE_LOCK_COORDINATE_TOLERANCE_KM:
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail=(
                                    f"{label} location deviates {deviation_km:.1f}km from the locked price route corridor "
                                    f"(maximum allowed: {self.PRICE_LOCK_COORDINATE_TOLERANCE_KM:.1f}km). "
                                    "Please generate a live fare estimate."
                                ),
                            )

                    matched_price_lock = candidate_lock
                    # Map price lock into estimate snapshot representation
                    estimate = FareEstimate(
                        id=candidate_lock.id,
                        category_id=candidate_lock.category_id,
                        fare_rule_id=candidate_lock.fare_rule_id,
                        pickup_latitude=candidate_lock.pickup_latitude,
                        pickup_longitude=candidate_lock.pickup_longitude,
                        destination_latitude=candidate_lock.destination_latitude,
                        destination_longitude=candidate_lock.destination_longitude,
                        distance_km=candidate_lock.distance_km,
                        estimated_duration_minutes=candidate_lock.duration_minutes,
                        estimated_fare_cents=candidate_lock.locked_fare_cents,
                        surge_multiplier=candidate_lock.surge_multiplier,
                        expires_at=candidate_lock.expires_at
                    )
                elif pickup_latitude is None or pickup_longitude is None or destination_latitude is None or destination_longitude is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Fare estimate or price lock '{estimate_id}' was not found or has expired. Please calculate a live fare."
                    )

        if not estimate:
            if pickup_latitude is None or pickup_longitude is None or destination_latitude is None or destination_longitude is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Valid pickup and destination coordinates are required to create a ride request when estimate_id is omitted."
                )
            from backend.application.services.fare_service import FareService
            fare_svc = FareService(self.db)
            est_data = await fare_svc.calculate_estimate(
                category_id=cat.id,
                pickup_lat=pickup_latitude,
                pickup_lng=pickup_longitude,
                dest_lat=destination_latitude,
                dest_lng=destination_longitude
            )
            stmt_est = select(FareEstimate).where(FareEstimate.id == est_data["estimate_id"])
            estimate = (await self.db.execute(stmt_est)).scalar_one()

        from backend.application.services.service_area_service import ServiceAreaService
        service_areas = ServiceAreaService(self.db)
        serviceability = await service_areas.evaluate_route_serviceability(
            pickup_lat=estimate.pickup_latitude,
            pickup_lng=estimate.pickup_longitude,
            destination_lat=estimate.destination_latitude,
            destination_lng=estimate.destination_longitude,
            lock_for_booking=True,
            actual_route_distance_km=estimate.distance_km,
        )
        service_area = serviceability.origin_zone
        for stop_data in stops or []:
            try:
                stop_lat = float(stop_data["latitude"])
                stop_lng = float(stop_data["longitude"])
            except (KeyError, TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Each intermediate stop requires valid latitude and longitude coordinates.")
            if not (-90 <= stop_lat <= 90 and -180 <= stop_lng <= 180):
                raise HTTPException(status_code=400, detail="Intermediate stop coordinates are outside valid geographic ranges.")
            await service_areas.require_stop_allowed(serviceability, stop_lat, stop_lng)

        now = datetime.now(timezone.utc)

        expires_at = estimate.expires_at if estimate.expires_at.tzinfo else estimate.expires_at.replace(tzinfo=timezone.utc)
        if now > expires_at:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Fare estimate has expired. Please recalculate.")

        # Check active ride to prevent duplicate concurrent bookings
        active_ride_stmt = select(Ride).where(
            Ride.customer_id == customer.id,
            Ride.status.in_(ACTIVE_RIDE_STATUSES)
        )
        if booking_idempotency_key:
            active_ride_stmt = active_ride_stmt.where(
                or_(
                    Ride.booking_idempotency_key.is_(None),
                    Ride.booking_idempotency_key != booking_idempotency_key,
                )
            )
        existing_active = (await self.db.execute(active_ride_stmt)).scalars().first()
        if existing_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"You already have an active journey (#{existing_active.id[:8]}) in status '{existing_active.status}'. Please complete or cancel it before requesting a new ride."
            )

        # Generate secure trip OTP
        start_otp = generate_secure_otp(6)

        # Apply promo code discount if provided
        discount_cents = 0
        promo_id = None
        if promo_code:
            from backend.application.services.promo_pass_service import PromoPassService
            val = await PromoPassService.validate_promo_code(
                session=self.db,
                code_str=promo_code,
                customer_user_id=customer_user_id,
                category_id=estimate.category_id,
                fare_cents=estimate.estimated_fare_cents
            )
            discount_cents = val["discount_cents"]
            promo_id = val["promo_id"]

        ride = Ride(
            customer_id=customer.id,
            vehicle_category_id=estimate.category_id,
            fare_rule_id=estimate.fare_rule_id,
            service_area_id=service_area.id,
            destination_service_area_id=serviceability.destination_zone.id if serviceability.destination_zone else None,
            corridor_id=serviceability.corridor_id,
            trip_scope=serviceability.trip_scope,
            status=RideStatus.REQUESTED.value,
            pickup_address=pickup_address,
            pickup_latitude=estimate.pickup_latitude,
            pickup_longitude=estimate.pickup_longitude,
            destination_address=destination_address,
            destination_latitude=estimate.destination_latitude,
            destination_longitude=estimate.destination_longitude,
            start_otp=start_otp,
            booking_idempotency_key=booking_idempotency_key,
            booking_request_hash=booking_request_hash,
            estimated_distance_km=estimate.distance_km,
            estimated_duration_minutes=estimate.estimated_duration_minutes,
            estimated_fare_cents=estimate.estimated_fare_cents,
            route_fare_breakdown_json=estimate.route_fare_breakdown_json,
            final_fare_cents=max(0, estimate.estimated_fare_cents - discount_cents),
            payment_method=payment_method,
            is_scheduled=is_scheduled,
            scheduled_pickup_time=scheduled_pickup_time,
            promo_code_id=promo_id,
            discount_cents=discount_cents,
            booking_for_self=booking_for_self,
            passenger_name=passenger_name,
            passenger_phone=passenger_phone,
            booking_mode=booking_mode or "STANDARD",
            business_cost_center=business_cost_center,
        )
        self.db.add(ride)
        await self.db.flush()

        # If booking was made using a persisted 24h price lock, mark lock consumed
        if matched_price_lock:
            matched_price_lock.status = "CONSUMED"
            matched_price_lock.consumed_at = datetime.now(timezone.utc)
            matched_price_lock.consumed_ride_id = ride.id

        # Add intermediate stops if provided
        if stops:
            from backend.domain.models import RideStop
            for idx, stop_data in enumerate(stops, start=1):
                r_stop = RideStop(
                    ride_id=ride.id,
                    sequence_order=idx,
                    address=stop_data.get("address", ""),
                    latitude=stop_data.get("latitude", 0.0),
                    longitude=stop_data.get("longitude", 0.0)
                )
                self.db.add(r_stop)

        # Record initial status event
        event = RideStatusEvent(
            ride_id=ride.id,
            previous_status=None,
            new_status=RideStatus.REQUESTED.value,
            triggered_by_user_id=customer_user_id,
            trigger_actor=ActorRole.CUSTOMER.value,
            notes="Scheduled ride requested" if is_scheduled else "Ride requested by guest"
        )
        self.db.add(event)

        # Persist route geometry in the same database transaction as the booking.
        # If a customer selected an alternative that is no longer available, the
        # entire booking rolls back instead of creating an undispatchable ride.
        intermediate_coords = [
            (float(s["latitude"]), float(s["longitude"]))
            for s in (stops or [])
            if s.get("latitude") is not None and s.get("longitude") is not None
        ] or None
        selected_route = await self.persist_ride_route(
            ride,
            intermediate_stops=intermediate_coords,
            selected_route_index=selected_route_index,
        )
        await self.db.commit()
        await self.db.refresh(ride)

        ride_snapshot = {
            "ride_id": ride.id,
            "status": ride.status,
            "category_id": ride.vehicle_category_id,
            "start_otp": ride.start_otp,
            "estimated_fare_cents": ride.estimated_fare_cents,
            "pickup_address": ride.pickup_address,
            "destination_address": ride.destination_address,
            "requested_at": ride.requested_at.isoformat(),
        }
        if selected_route is not None:
            ride_snapshot["selected_route_index"] = selected_route_index
            ride_snapshot["route_label"] = selected_route.route_label
            ride_snapshot["estimated_distance_km"] = round(float(ride.estimated_distance_km), 2)
            ride_snapshot["estimated_duration_minutes"] = round(float(ride.estimated_duration_minutes), 1)
            ride_snapshot["route_polyline"] = selected_route.polyline

        # Trigger Smart Dispatch Engine immediately for on-demand ride booking
        if not is_scheduled:
            self.schedule_background_dispatch(ride_snapshot["ride_id"])

        return ride_snapshot

    async def persist_ride_route(
        self,
        ride: Ride,
        intermediate_stops: Optional[List[Tuple[float, float]]] = None,
        selected_route_index: int = 0,
    ):
        """Persist the exact requested road alternative atomically with its booking."""
        idx = int(selected_route_index or 0)
        if idx < 0 or idx > 2:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="selected_route_index must be between 0 and 2.",
            )

        try:
            from backend.application.services.mapbox_modular_services import MapRoutingService
            from backend.application.services.vehicle_routing import resolve_vehicle_class_for_category
            from backend.domain.models import RideRoute

            vehicle_class = await resolve_vehicle_class_for_category(
                self.db, ride.vehicle_category_id
            )
            routing_service = MapRoutingService()
            route_data = await routing_service.calculate_route(
                origin=(ride.pickup_latitude, ride.pickup_longitude),
                destination=(ride.destination_latitude, ride.destination_longitude),
                intermediate_stops=intermediate_stops,
                alternatives=(idx > 0),
                allow_estimated_fallback=False,
                vehicle_class=vehicle_class,
            )
            if not isinstance(route_data, dict) or not route_data.get("success"):
                raise ValueError("Verified road routing is unavailable.")

            routes = route_data.get("routes")
            if isinstance(routes, list) and routes:
                if idx >= len(routes):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="The selected route alternative is no longer available. Refresh route options before booking.",
                    )
                chosen_data = routes[idx]
            elif idx == 0:
                chosen_data = route_data
            else:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The selected route alternative is no longer available. Refresh route options before booking.",
                )

            from backend.application.services.vehicle_routing import (
                add_route_profile_marker,
                resolve_vehicle_class,
            )
            expected_provider = f"VALHALLA_OSM_{resolve_vehicle_class(vehicle_class).upper()}"
            if not isinstance(chosen_data, dict) or chosen_data.get("provider") != expected_provider:
                raise ValueError("The selected road route does not match the booked vehicle profile.")

            points = chosen_data.get("points") if isinstance(chosen_data, dict) else None
            if not isinstance(points, list) or len(points) < 2:
                raise ValueError("The selected road route has no verified geometry.")

            saved = RideRoute(
                ride_id=ride.id,
                polyline=str(chosen_data.get("polyline") or ""),
                waypoints_json=json.dumps(points),
                steps_json=json.dumps(
                    chosen_data.get("steps") if isinstance(chosen_data.get("steps"), list) else [],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                distance_km=float(chosen_data.get("distance_km") or 0.0),
                duration_minutes=float(chosen_data.get("duration_minutes") or 0.0),
                traffic_aware=False,
                route_label=add_route_profile_marker(
                    expected_provider,
                    chosen_data.get("route_label") or "Verified vehicle-access route",
                ),
            )
            # A savepoint keeps the booking transaction atomic if route persistence
            # fails. Every new booking needs a persisted vehicle-aware road route.
            async with self.db.begin_nested():
                self.db.add(saved)
                await self.db.flush()
                if idx > 0:
                    ride.estimated_distance_km = float(chosen_data.get("distance_km") or ride.estimated_distance_km)
                    ride.estimated_duration_minutes = float(chosen_data.get("duration_minutes") or ride.estimated_duration_minutes)
                    ride.route_preference = str(chosen_data.get("route_label") or f"Alternative {idx}")[:32]
                    await self.db.flush()
            return saved
        except HTTPException:
            raise
        except Exception as route_err:
            logger.warning("Failed to persist planned RideRoute for ride %s: %s", ride.id, route_err)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "A verified road route could not be persisted for this vehicle. "
                    "The booking was not created; retry when vehicle-aware routing is available."
                ),
            ) from route_err

    @staticmethod
    def _is_testing_env() -> bool:
        return os.environ.get("TESTING", "").strip().lower() in ("1", "true", "yes")

    @staticmethod
    def _on_background_dispatch_done(ride_id: str, task: asyncio.Task) -> None:
        _ACTIVE_DISPATCH_TASKS.discard(task)
        if task.cancelled():
            logger.warning("Background dispatch task cancelled for ride %s", ride_id)
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Unhandled exception in background dispatch task for ride %s: %s", ride_id, exc, exc_info=exc)

    @classmethod
    def schedule_background_dispatch(
        cls,
        ride_id: str,
        *,
        respect_testing_env: bool = True,
    ) -> Optional[asyncio.Task]:
        """Launch and strongly track background smart dispatch for a committed ride."""
        if respect_testing_env and cls._is_testing_env():
            return None
        try:
            task = asyncio.create_task(cls._background_dispatch(ride_id), name=f"smart-dispatch:{ride_id}")
        except RuntimeError as rt_err:
            logger.warning("No running event loop to schedule background dispatch for ride %s: %s", ride_id, rt_err)
            return None
        _ACTIVE_DISPATCH_TASKS.add(task)
        task.add_done_callback(lambda t, rid=ride_id: cls._on_background_dispatch_done(rid, t))
        return task

    @staticmethod
    async def _record_dispatch_failure(ride_id: str, exc: Exception) -> None:
        """Persist and broadcast observable failure metadata so dispatch errors are never silent."""
        now_iso = datetime.now(timezone.utc).isoformat()
        error_summary = f"{type(exc).__name__}: {exc}"[:500]
        try:
            await redis_client.set_json(
                f"dispatch:failure:{ride_id}",
                {
                    "ride_id": ride_id,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:400],
                    "failed_at": now_iso,
                    "recovery_pending": True,
                },
                ex=900,
            )
        except Exception as redis_err:
            logger.warning("Failed to cache dispatch failure state for ride %s: %s", ride_id, redis_err)

        try:
            from backend.infrastructure.database.session import async_session_maker
            from backend.domain.models import RideOperationalEvent
            async with async_session_maker() as err_session:
                ride_exists = (
                    await err_session.execute(select(Ride.id).where(Ride.id == ride_id))
                ).scalar_one_or_none()
                if ride_exists:
                    err_session.add(RideOperationalEvent(
                        ride_id=ride_id,
                        actor_user_id=None,
                        action="DISPATCH_FAILED",
                        details_json=json.dumps({
                            "error": error_summary,
                            "failed_at": now_iso,
                            "recovery_pending": True,
                        }),
                    ))
                    await err_session.commit()
        except Exception as db_err:
            logger.warning("Failed to persist DISPATCH_FAILED event for ride %s: %s", ride_id, db_err)

        try:
            from backend.api.routes.ws import ws_manager
            await ws_manager.broadcast_to_ride(ride_id, {
                "event": "DISPATCH_UPDATE",
                "event_type": "DISPATCH_UPDATE",
                "ride_id": ride_id,
                "status": "DISPATCH_RETRY_PENDING",
                "message": "Retrying driver search automatically.",
                "timestamp": now_iso,
            })
        except Exception as ws_err:
            logger.warning("Failed to broadcast dispatch retry update for ride %s: %s", ride_id, ws_err)

    @staticmethod
    async def _background_dispatch(ride_id: str) -> None:
        """Invokes SmartDispatchService in an isolated async database session."""
        try:
            from backend.infrastructure.database.session import async_session_maker
            from backend.application.services.smart_dispatch_service import SmartDispatchService
            async with async_session_maker() as session:
                svc = SmartDispatchService(session)
                await svc.search_and_dispatch(ride_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Background dispatch failed for ride %s: %s", ride_id, exc, exc_info=True)
            await RideService._record_dispatch_failure(ride_id, exc)

    async def accept_ride_atomic(self, driver_user_id: str, ride_id: str, assignment_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Backward-compatible ride API adapter.

        All offer acceptance invariants live in SmartDispatchService so the
        /rides and /dispatch APIs cannot diverge on expiry, eligibility,
        service-area, vehicle, availability, or concurrent assignment checks.
        """
        from backend.application.services.smart_dispatch_service import SmartDispatchService

        result = await SmartDispatchService(self.db).accept_offer(
            driver_user_id=driver_user_id,
            ride_id=ride_id,
            assignment_id=assignment_id,
        )
        ride = await self.get_ride_by_id(ride_id)
        # Preserve the established /rides/{ride_id}/accept response contract.
        return {
            "ride_id": result["ride_id"],
            "status": RideStatus.ASSIGNED.value,
            "assigned_driver_id": result["driver_id"],
            "assigned_at": result["assigned_at"],
            "pickup_address": ride.pickup_address,
            "destination_address": ride.destination_address,
        }

    async def driver_arrived(
        self,
        driver_user_id: str,
        ride_id: str,
        driver_latitude: Optional[float] = None,
        driver_longitude: Optional[float] = None
    ) -> Dict[str, Any]:
        ride = (await self.db.execute(select(Ride).where(Ride.id == ride_id).with_for_update())).scalar_one_or_none()
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")
        driver = await self._get_driver_by_user_id(driver_user_id)

        if ride.assigned_driver_id != driver.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the assigned chauffeur for this trip.")

        RideStateMachine.validate_transition(ride.status, RideStatus.ARRIVED.value, ActorRole.DRIVER.value)

        # Task 062: Proximity verification (500m radius)
        if driver_latitude is None or driver_longitude is None:
            loc_stmt = (
                select(DriverLocation)
                .where(DriverLocation.driver_id == driver.id)
                .order_by(DriverLocation.recorded_at.desc())
            )
            loc_res = await self.db.execute(loc_stmt)
            latest_loc = loc_res.scalars().first()
            if latest_loc:
                driver_latitude = latest_loc.latitude
                driver_longitude = latest_loc.longitude

        if driver_latitude is not None and driver_longitude is not None and ride.pickup_latitude is not None and ride.pickup_longitude is not None:
            import math
            dlat = math.radians(driver_latitude - ride.pickup_latitude)
            dlon = math.radians(driver_longitude - ride.pickup_longitude)
            a = math.sin(dlat / 2)**2 + math.cos(math.radians(ride.pickup_latitude)) * math.cos(math.radians(driver_latitude)) * math.sin(dlon / 2)**2
            c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
            distance_meters = 6371000 * c
            MAX_ARRIVAL_PROXIMITY_METERS = 500
            if distance_meters > MAX_ARRIVAL_PROXIMITY_METERS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Arrival verification failed: You are {round(distance_meters)}m from pickup point. Must be within {MAX_ARRIVAL_PROXIMITY_METERS}m to mark arrived."
                )

        now = datetime.now(timezone.utc)
        ride.status = RideStatus.ARRIVED.value
        ride.arrived_at = now

        event = RideStatusEvent(
            ride_id=ride.id,
            previous_status=RideStatus.ASSIGNED.value,
            new_status=RideStatus.ARRIVED.value,
            triggered_by_user_id=driver_user_id,
            trigger_actor=ActorRole.DRIVER.value,
            notes="Chauffeur arrived at pickup location"
        )
        self.db.add(event)
        await self.db.commit()

        await self._broadcast_ride_update(ride.id, RideStatus.ARRIVED.value)

        return {"ride_id": ride.id, "status": ride.status, "arrived_at": now.isoformat()}

    async def _latest_clean_driver_gps(self, driver_id: str, now: datetime):
        """Return a fresh, high-confidence GPS fix or reject trip state changes."""
        from backend.domain.models import DriverLocation

        result = await self.db.execute(
            select(DriverLocation)
            .where(DriverLocation.driver_id == driver_id)
            .order_by(DriverLocation.recorded_at.desc(), DriverLocation.id.desc())
            .limit(1)
        )
        fix = result.scalar_one_or_none()
        if fix is None:
            raise HTTPException(status_code=409, detail="A fresh GPS fix is required. Enable precise location and retry.")

        recorded_at = fix.recorded_at
        if recorded_at.tzinfo is None:
            recorded_at = recorded_at.replace(tzinfo=timezone.utc)
        age_seconds = (now - recorded_at).total_seconds()
        if age_seconds < -10 or age_seconds > self.OTP_GPS_MAX_AGE_SECONDS:
            raise HTTPException(status_code=409, detail="GPS location is stale. Wait for a fresh location update and retry.")
        if str(fix.source or "").strip().upper() != "GPS":
            raise HTTPException(status_code=409, detail="A device GPS fix is required to verify trip departure.")
        if fix.accuracy is None or not math.isfinite(float(fix.accuracy)) or not 0 < float(fix.accuracy) <= 40.0:
            raise HTTPException(status_code=409, detail="GPS accuracy is not sufficient. Move to an open area and retry.")
        spoof_risk = float(fix.spoof_risk_score or 0.0)
        if not math.isfinite(spoof_risk) or spoof_risk >= 0.5:
            raise HTTPException(status_code=409, detail="GPS integrity check failed. Disable mock location and retry.")
        latitude, longitude = float(fix.latitude), float(fix.longitude)
        if not math.isfinite(latitude) or not math.isfinite(longitude) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise HTTPException(status_code=409, detail="GPS coordinates are invalid. Wait for a clean device GPS fix.")
        try:
            flags = json.loads(fix.quality_flags_json or "[]")
        except (TypeError, json.JSONDecodeError):
            flags = ["GPS_QUALITY_FLAGS_UNREADABLE"]
        blocked_flags = {
            "MOCK_LOCATION_REPORTED", "LOW_ACCURACY", "IMPLAUSIBLE_DISPLACEMENT",
            "IMPLAUSIBLE_SPEED", "GPS_QUALITY_FLAGS_UNREADABLE",
        }
        if not isinstance(flags, list) or any(str(flag).upper() in blocked_flags for flag in flags):
            raise HTTPException(status_code=409, detail="GPS integrity or accuracy check failed. Wait for a clean GPS fix.")
        return fix, recorded_at

    async def start_trip_with_otp(self, driver_user_id: str, ride_id: str, otp_code: str) -> Dict[str, Any]:
        from backend.domain.models import RideOperationalEvent

        ride_result = await self.db.execute(select(Ride).where(Ride.id == ride_id).with_for_update())
        ride = ride_result.scalar_one_or_none()
        if ride is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")
        driver = await self._get_driver_by_user_id(driver_user_id)

        if ride.assigned_driver_id != driver.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not authorized for this ride.")
        if ride.status != RideStatus.ARRIVED.value:
            raise HTTPException(status_code=409, detail="Passenger OTP can only be verified after the driver has arrived at pickup.")

        prior_verification = (
            await self.db.execute(
                select(RideOperationalEvent)
                .where(
                    RideOperationalEvent.ride_id == ride.id,
                    RideOperationalEvent.actor_user_id == driver_user_id,
                    RideOperationalEvent.action == "PASSENGER_OTP_VERIFIED",
                )
                .order_by(RideOperationalEvent.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if ride.otp_verified and prior_verification:
            return {
                "ride_id": ride.id,
                "status": ride.status,
                "otp_verified": True,
                "next_action": "CONFIRM_DEPARTURE",
                "message": "Passenger is verified. Confirm departure only after the vehicle physically leaves pickup.",
            }

        start_check_result = await self.db.execute(select(RideOperationalEvent).where(
            RideOperationalEvent.ride_id == ride.id,
            RideOperationalEvent.actor_user_id == driver_user_id,
            RideOperationalEvent.action == "START_CHECKLIST"
        ).order_by(RideOperationalEvent.created_at.desc()).limit(1))
        start_check = start_check_result.scalar_one_or_none()
        if start_check:
            try:
                checks = json.loads(start_check.details_json) if start_check else {}
            except (TypeError, json.JSONDecodeError):
                checks = {}
            if not all(checks.get(key) is True for key in ("passenger_present", "vehicle_safe", "belongings_checked", "route_confirmed")):
                raise HTTPException(status_code=409, detail="Complete and save all pre-departure checks before passenger verification.")

        otp_attempt_key = f"ride_otp_attempts:{ride.id}"
        try:
            current_attempts = await redis_client.get(otp_attempt_key)
            if current_attempts and int(current_attempts) >= 5:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many failed OTP attempts. Please ask the passenger to confirm the ride or contact support.",
                )
        except HTTPException:
            raise
        except Exception:
            pass

        if not verify_otp_constant_time(otp_code.strip(), ride.start_otp):
            try:
                attempts = await redis_client.incr(otp_attempt_key)
                if attempts == 1:
                    await redis_client.expire(otp_attempt_key, 1800)
            except Exception:
                pass
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid authorization passcode. Please verify with passenger.")

        # Wrong codes are rejected independently of GPS availability. A correct code
        # still requires a fresh, trusted device location at the booked pickup point.
        if ride.pickup_latitude is None or ride.pickup_longitude is None:
            raise HTTPException(status_code=409, detail="Pickup coordinates are missing. Correct the pickup pin before passenger verification.")
        now = datetime.now(timezone.utc)
        fix, fix_recorded_at = await self._latest_clean_driver_gps(driver.id, now)
        pickup_distance_m = self._coordinate_distance_km(
            float(fix.latitude), float(fix.longitude),
            float(ride.pickup_latitude), float(ride.pickup_longitude),
        ) * 1000.0
        if pickup_distance_m > self.OTP_PICKUP_RADIUS_METERS:
            raise HTTPException(status_code=409, detail="Move to the booked pickup point before verifying the passenger OTP.")

        try:
            await redis_client.delete(otp_attempt_key)
        except Exception:
            pass

        ride.otp_verified = True
        verification_details = {
            "baseline_latitude": float(fix.latitude),
            "baseline_longitude": float(fix.longitude),
            "baseline_accuracy_m": float(fix.accuracy),
            "baseline_recorded_at": fix_recorded_at.isoformat(),
            "pickup_distance_m": round(pickup_distance_m, 1),
            "gps_source": str(fix.source),
        }
        self.db.add(RideOperationalEvent(
            ride_id=ride.id,
            actor_user_id=driver_user_id,
            action="PASSENGER_OTP_VERIFIED",
            details_json=json.dumps(verification_details, ensure_ascii=False),
            created_at=now,
        ))
        await self.db.commit()

        # OTP proves passenger handover only. The trip meter and navigation remain stopped
        # until a second, fresh GPS fix proves the vehicle has physically left pickup.
        return {
            "ride_id": ride.id,
            "status": ride.status,
            "otp_verified": True,
            "next_action": "CONFIRM_DEPARTURE",
            "verified_at": now.isoformat(),
            "message": "Passenger verified. The trip starts only after GPS confirms physical departure from pickup.",
        }

    async def confirm_trip_departure(self, driver_user_id: str, ride_id: str) -> Dict[str, Any]:
        from backend.domain.models import RideOperationalEvent

        ride_result = await self.db.execute(select(Ride).where(Ride.id == ride_id).with_for_update())
        ride = ride_result.scalar_one_or_none()
        if ride is None:
            raise HTTPException(status_code=404, detail="Ride not found.")
        driver = await self._get_driver_by_user_id(driver_user_id)
        if ride.assigned_driver_id != driver.id:
            raise HTTPException(status_code=403, detail="You are not authorized for this ride.")
        if ride.status == RideStatus.IN_PROGRESS.value and ride.started_at is not None:
            return {"ride_id": ride.id, "status": ride.status, "started_at": ride.started_at.isoformat(), "already_started": True}
        if ride.status != RideStatus.ARRIVED.value:
            raise HTTPException(status_code=409, detail="Trip departure can only be confirmed from the arrived-at-pickup state.")
        if not ride.otp_verified:
            raise HTTPException(status_code=409, detail="Verify the passenger OTP before confirming departure.")

        otp_event = (
            await self.db.execute(
                select(RideOperationalEvent)
                .where(
                    RideOperationalEvent.ride_id == ride.id,
                    RideOperationalEvent.actor_user_id == driver_user_id,
                    RideOperationalEvent.action == "PASSENGER_OTP_VERIFIED",
                )
                .order_by(RideOperationalEvent.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if otp_event is None:
            raise HTTPException(status_code=409, detail="Passenger verification record is missing. Verify OTP again at pickup.")
        try:
            baseline = json.loads(otp_event.details_json or "{}")
            baseline_lat = float(baseline["baseline_latitude"])
            baseline_lng = float(baseline["baseline_longitude"])
            baseline_accuracy = float(baseline["baseline_accuracy_m"])
            baseline_at = datetime.fromisoformat(str(baseline["baseline_recorded_at"]).replace("Z", "+00:00"))
            if baseline_at.tzinfo is None:
                baseline_at = baseline_at.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            raise HTTPException(status_code=409, detail="Pickup GPS verification data is invalid. Verify passenger OTP again.")

        now = datetime.now(timezone.utc)
        current_fix, current_recorded_at = await self._latest_clean_driver_gps(driver.id, now)
        verification_event_at = otp_event.created_at or baseline_at
        if verification_event_at.tzinfo is None:
            verification_event_at = verification_event_at.replace(tzinfo=timezone.utc)
        if current_recorded_at <= baseline_at or current_recorded_at <= verification_event_at:
            raise HTTPException(status_code=409, detail="Waiting for a new GPS location after passenger verification. Move the vehicle and retry.")

        displacement_m = self._coordinate_distance_km(
            baseline_lat, baseline_lng, float(current_fix.latitude), float(current_fix.longitude)
        ) * 1000.0
        accuracy_allowance_m = baseline_accuracy + float(current_fix.accuracy)
        required_displacement_m = max(
            self.MIN_DEPARTURE_DISPLACEMENT_METERS,
            min(80.0, accuracy_allowance_m),
        )
        if displacement_m < required_displacement_m:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Trip has not started because GPS shows the vehicle is still at pickup. "
                    f"Move away from pickup; at least {required_displacement_m:.0f} metres of verified movement is required."
                ),
            )

        RideStateMachine.validate_transition(ride.status, RideStatus.IN_PROGRESS.value, ActorRole.DRIVER.value)
        previous = ride.status
        ride.status = RideStatus.IN_PROGRESS.value
        ride.started_at = now
        self.db.add(RideStatusEvent(
            ride_id=ride.id,
            previous_status=previous,
            new_status=RideStatus.IN_PROGRESS.value,
            triggered_by_user_id=driver_user_id,
            trigger_actor=ActorRole.DRIVER.value,
            notes="Trip commenced after passenger OTP verification and GPS-confirmed departure from pickup",
        ))
        self.db.add(RideOperationalEvent(
            ride_id=ride.id,
            actor_user_id=driver_user_id,
            action="TRIP_DEPARTURE_CONFIRMED",
            details_json=json.dumps({
                "baseline_recorded_at": baseline_at.isoformat(),
                "departure_recorded_at": current_recorded_at.isoformat(),
                "displacement_m": round(displacement_m, 1),
                "required_displacement_m": round(required_displacement_m, 1),
                "departure_accuracy_m": float(current_fix.accuracy),
            }, ensure_ascii=False),
            created_at=now,
        ))
        await self.db.commit()
        await self._broadcast_ride_update(ride.id, RideStatus.IN_PROGRESS.value)
        return {"ride_id": ride.id, "status": ride.status, "started_at": now.isoformat(), "departure_distance_m": round(displacement_m, 1)}

    async def finish_trip(
        self,
        driver_user_id: str,
        ride_id: str,
        actual_distance_km: Optional[float] = None,
        actual_duration_minutes: Optional[float] = None
    ) -> Dict[str, Any]:
        ride = (await self.db.execute(select(Ride).where(Ride.id == ride_id).with_for_update())).scalar_one_or_none()
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")
        driver = await self._get_driver_by_user_id(driver_user_id)

        if ride.assigned_driver_id != driver.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not authorized for this ride.")

        from backend.domain.models import RideOperationalEvent
        checklist_result = await self.db.execute(select(RideOperationalEvent).where(
            RideOperationalEvent.ride_id == ride.id,
            RideOperationalEvent.actor_user_id == driver_user_id,
            RideOperationalEvent.action == "COMPLETION_CHECKLIST"
        ).order_by(RideOperationalEvent.created_at.desc()).limit(1))
        completion_checklist = checklist_result.scalar_one_or_none()
        if completion_checklist:
            try:
                checks = json.loads(completion_checklist.details_json) if completion_checklist else {}
            except (TypeError, json.JSONDecodeError):
                checks = {}
            if not all(checks.get(key) is True for key in ("passenger_belongings_returned", "vehicle_cabin_checked", "dropoff_safe", "fare_explained")):
                raise HTTPException(status_code=409, detail="Complete and save all trip completion checks before finishing.")

        if ride.status not in (RideStatus.IN_PROGRESS.value, RideStatus.PAUSED.value):
            raise HTTPException(status_code=409, detail="Only an active trip can be completed.")

        RideStateMachine.validate_transition(ride.status, RideStatus.COMPLETED.value, ActorRole.DRIVER.value)

        prev_status = ride.status
        now = datetime.now(timezone.utc)
        ride.status = RideStatus.COMPLETED.value
        ride.completed_at = now
        ride.actual_distance_km = actual_distance_km or ride.estimated_distance_km
        ride.actual_duration_minutes = actual_duration_minutes or ride.estimated_duration_minutes
        # Incorporate waiting charges and promo discounts into final_fare_cents
        ride.final_fare_cents = max(0, ride.estimated_fare_cents + ride.waiting_charge_cents - ride.discount_cents)

        # Free driver availability
        avail_stmt = (
            update(DriverAvailability)
            .where(DriverAvailability.driver_id == driver.id)
            .values(is_busy=False, updated_at=now)
        )
        await self.db.execute(avail_stmt)

        # Update driver stats and driver_wallets table
        driver.total_trips += 1
        from backend.application.services.commission_service import CommissionService
        fare_cents = int(ride.final_fare_cents or ride.estimated_fare_cents or 0)
        snap = await CommissionService.calculate_for_ride(
            self.db,
            gross_cents=fare_cents,
            category_id=getattr(ride, "vehicle_category_id", None) or getattr(ride, "category_id", None),
            effective_at=getattr(ride, "completed_at", None) or getattr(ride, "requested_at", None) or now,
            calculation_basis="RIDE_COMPLETION",
        )
        commission_cents = snap.commission_cents
        await CommissionService.record_ride_snapshot(
            self.db,
            ride_id=ride.id,
            snapshot=snap,
            category_id=getattr(ride, "vehicle_category_id", None) or getattr(ride, "category_id", None),
            commission_classification="RECEIVABLE" if ride.payment_method == "CASH" else "PAYABLE",
            currency="INR",
        )

        stmt_w = select(DriverWallet).where(DriverWallet.driver_id == driver.id).with_for_update()
        d_wallet = (await self.db.execute(stmt_w)).scalar_one_or_none()
        if not d_wallet:
            d_wallet = DriverWallet(driver_id=driver.id, balance_cents=0, currency="INR")
            self.db.add(d_wallet)
            await self.db.flush()

        if ride.payment_method == "CASH":
            # For CASH rides: Record gross cash earning and commission receivable separately.
            # Do NOT immediately deduct commission from the driver's wallet.
            existing_comm = (await self.db.execute(select(DriverLedgerEntry).where(
                DriverLedgerEntry.driver_id == driver.id,
                DriverLedgerEntry.reference_id == ride.id,
                DriverLedgerEntry.category.in_(["COMMISSION_RECEIVABLE", "COMMISSION"])
            ))).scalar_one_or_none()
            if not existing_comm:
                self.db.add(DriverLedgerEntry(
                    id=str(uuid.uuid4()),
                    driver_id=driver.id,
                    entry_type="CREDIT",
                    category="CASH_TRIP_EARNING",
                    amount_cents=fare_cents,
                    balance_after_cents=d_wallet.balance_cents,
                    reference_id=ride.id,
                    description=f"Gross cash earning for ride #{ride.id[:8]}",
                    created_at=now
                ))
                if commission_cents > 0:
                    self.db.add(DriverLedgerEntry(
                        id=str(uuid.uuid4()),
                        driver_id=driver.id,
                        entry_type="DEBIT",
                        category="COMMISSION_RECEIVABLE",
                        amount_cents=-commission_cents,
                        balance_after_cents=d_wallet.balance_cents,
                        reference_id=ride.id,
                        description=f"Platform commission receivable ({snap.percentage}% v{snap.version}) for cash ride #{ride.id[:8]}",
                        created_at=now
                    ))
        elif ride.payment_method == "WALLET":
            # For WALLET rides: Credit gross earning and record commission payable separately.
            existing_earn = (await self.db.execute(select(DriverLedgerEntry).where(
                DriverLedgerEntry.driver_id == driver.id,
                DriverLedgerEntry.reference_id == ride.id,
                DriverLedgerEntry.category == "TRIP_EARNING"
            ))).scalar_one_or_none()
            if not existing_earn:
                d_wallet.balance_cents += fare_cents
                d_wallet.updated_at = now
                self.db.add(DriverLedgerEntry(
                    id=str(uuid.uuid4()),
                    driver_id=driver.id,
                    entry_type="CREDIT",
                    category="TRIP_EARNING",
                    amount_cents=fare_cents,
                    balance_after_cents=d_wallet.balance_cents,
                    reference_id=ride.id,
                    description=f"Gross earnings for wallet-paid ride #{ride.id[:8]}",
                    created_at=now
                ))
                existing_comm = (await self.db.execute(select(DriverLedgerEntry).where(
                    DriverLedgerEntry.driver_id == driver.id,
                    DriverLedgerEntry.reference_id == ride.id,
                    DriverLedgerEntry.category.in_(["COMMISSION_PAYABLE", "COMMISSION"])
                ))).scalar_one_or_none()
                if not existing_comm and commission_cents > 0:
                    self.db.add(DriverLedgerEntry(
                        id=str(uuid.uuid4()),
                        driver_id=driver.id,
                        entry_type="DEBIT",
                        category="COMMISSION_PAYABLE",
                        amount_cents=-commission_cents,
                        balance_after_cents=d_wallet.balance_cents,
                        reference_id=ride.id,
                        description=f"Platform commission ({snap.percentage}% v{snap.version}) for wallet-paid ride #{ride.id[:8]}",
                        created_at=now
                    ))

        # Debit commuter wallet if paid via WALLET
        cust_stmt = select(CustomerProfile).where(CustomerProfile.id == ride.customer_id)
        c_res = await self.db.execute(cust_stmt)
        cust_profile = c_res.scalars().first()
        if cust_profile and ride.payment_method == "WALLET":
            from backend.application.services.wallet_service import WalletService
            await WalletService.debit_wallet(
                session=self.db,
                user_id=cust_profile.user_id,
                amount_cents=fare_cents,
                transaction_type="RIDE_PAYMENT",
                reference_id=ride.id,
                description=f"Trip fare payment for ride #{ride.id[:8]}",
                idempotency_key=f"ride_wallet_deb_{ride.id}"
            )

        if cust_profile:
            await PromoPassService.attribute_referral_reward(self.db, cust_profile.user_id)

        # Create or reuse Payment entity cleanly to prevent duplicate idempotency key failures
        payment_idem = f"pay_ride_{ride.id}"
        payment = (
            await self.db.execute(
                select(Payment).where(
                    or_(Payment.ride_id == ride.id, Payment.idempotency_key == payment_idem)
                ).order_by(Payment.created_at.desc())
            )
        ).scalars().first()
        if not payment:
            payment = Payment(
                ride_id=ride.id,
                customer_id=ride.customer_id,
                driver_id=driver.id,
                amount_cents=ride.final_fare_cents,
                payment_method=ride.payment_method,
                status="PENDING" if ride.payment_method != "WALLET" else "PAID",
                idempotency_key=payment_idem,
            )
            self.db.add(payment)
            await self.db.flush()
        else:
            payment.driver_id = payment.driver_id or driver.id
            if payment.status in ("CREATED", "PENDING"):
                payment.amount_cents = ride.final_fare_cents
                if ride.payment_method == "WALLET":
                    payment.status = "PAID"

        event = RideStatusEvent(
            ride_id=ride.id,
            previous_status=prev_status,
            new_status=RideStatus.COMPLETED.value,
            triggered_by_user_id=driver_user_id,
            trigger_actor=ActorRole.DRIVER.value,
            notes="Trip completed safely by chauffeur"
        )
        self.db.add(event)
        await self.db.commit()

        await self._broadcast_ride_update(ride.id, RideStatus.COMPLETED.value, ride.final_fare_cents)

        return {
            "ride_id": ride.id,
            "status": ride.status,
            "final_fare_cents": ride.final_fare_cents,
            "completed_at": now.isoformat(),
            "payment_id": payment.id,
            "payment_status": payment.status
        }

    async def cancel_ride(
        self,
        user_id: str,
        role: str,
        ride_id: str,
        reason: str
    ) -> Dict[str, Any]:
        ride = (await self.db.execute(select(Ride).where(Ride.id == ride_id).with_for_update())).scalar_one_or_none()
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")
        actor_role = ActorRole.CUSTOMER.value if role == "customer" else (
            ActorRole.DRIVER.value if role == "driver" else ActorRole.ADMIN.value
        )
        if actor_role == ActorRole.CUSTOMER.value:
            cust = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == user_id))).scalar_one_or_none()
            if not cust or ride.customer_id != cust.id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not authorized to cancel this ride.")
        elif actor_role == ActorRole.DRIVER.value:
            drv = await self._get_driver_by_user_id(user_id)
            if ride.assigned_driver_id != drv.id:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not authorized to cancel this ride.")

        RideStateMachine.validate_transition(ride.status, RideStatus.CANCELLED.value, actor_role)

        now = datetime.now(timezone.utc)
        prev_status = ride.status
        ride.status = RideStatus.CANCELLED.value
        ride.cancelled_at = now
        ride.cancellation_reason = reason
        ride.cancelled_by_role = actor_role

        # Task 061: Cancellation fee calculation based on grace window
        cancellation_fee_cents = 0
        if actor_role == ActorRole.CUSTOMER.value and prev_status in (RideStatus.ASSIGNED.value, RideStatus.ARRIVED.value):
            # Grace window: 2 minutes (120 seconds) from assignment
            GRACE_PERIOD_SECONDS = 120
            assigned_time = ride.assigned_at
            if assigned_time:
                if assigned_time.tzinfo is None:
                    assigned_time = assigned_time.replace(tzinfo=timezone.utc)
                elapsed_seconds = (now - assigned_time).total_seconds()
                if elapsed_seconds > GRACE_PERIOD_SECONDS:
                    fare_rule = (await self.db.execute(select(FareRule).where(FareRule.id == ride.fare_rule_id))).scalar_one_or_none()
                    cancellation_fee_cents = fare_rule.cancellation_fee_cents if fare_rule else 1000

        # If a driver was assigned, free them
        if ride.assigned_driver_id:
            avail_stmt = (
                update(DriverAvailability)
                .where(DriverAvailability.driver_id == ride.assigned_driver_id)
                .values(is_busy=False, updated_at=now)
            )
            await self.db.execute(avail_stmt)

        # Cancel any live dispatch offers so drivers do not attempt to accept a cancelled ride
        cancelled_offer_drivers: List[Tuple[str, Optional[str]]] = []
        open_assignments = (
            await self.db.execute(
                select(RideAssignment, DriverProfile.user_id)
                .join(DriverProfile, DriverProfile.id == RideAssignment.driver_id)
                .where(
                    RideAssignment.ride_id == ride.id,
                    RideAssignment.status == "OFFERED",
                )
                .with_for_update()
            )
        ).all()
        for assignment, drv_user_id in open_assignments:
            assignment.status = "CANCELLED"
            assignment.is_accepted = False
            assignment.rejection_reason = "RIDE_CANCELLED"
            assignment.responded_at = now
            cancelled_offer_drivers.append((assignment.driver_id, drv_user_id))

        event = RideStatusEvent(
            ride_id=ride.id,
            previous_status=prev_status,
            new_status=RideStatus.CANCELLED.value,
            triggered_by_user_id=user_id,
            trigger_actor=actor_role,
            notes=f"Cancelled with reason: {reason}. Cancellation fee: {cancellation_fee_cents} paise"
        )
        self.db.add(event)
        await self.db.commit()

        if cancelled_offer_drivers:
            from backend.application.services.batch_dispatch_optimizer import batch_optimizer
            keys_to_delete: List[str] = [f"dispatch:failure:{ride.id}"]
            for drv_id, drv_uid in cancelled_offer_drivers:
                await batch_optimizer.release_driver_lock(drv_id, ride.id)
                keys_to_delete.extend([
                    f"dispatch:offer:{ride.id}:{drv_id}",
                    f"driver:active_offer:{drv_id}",
                ])
                if drv_uid:
                    keys_to_delete.append(f"driver:active_offer:{drv_uid}")
            try:
                await redis_client.delete_many(*list(dict.fromkeys(keys_to_delete)))
            except Exception as redis_err:
                logger.warning("Failed releasing cancelled offer keys for ride %s: %s", ride.id, redis_err)
            try:
                from backend.api.routes.ws import ws_manager
                refresh_msg = {
                    "event": "DISPATCH_REFRESH",
                    "type": "DISPATCH_REFRESH",
                    "ride_id": ride.id,
                    "timestamp": now.isoformat(),
                }
                for drv_id, _ in cancelled_offer_drivers:
                    await ws_manager.publish_to_driver(drv_id, refresh_msg)
            except Exception as ws_err:
                logger.warning("Failed publishing DISPATCH_REFRESH after ride %s cancellation: %s", ride.id, ws_err)

        await self._broadcast_ride_update(ride.id, RideStatus.CANCELLED.value)

        return {
            "ride_id": ride.id,
            "status": ride.status,
            "cancelled_at": now.isoformat(),
            "cancellation_fee_cents": cancellation_fee_cents
        }

    async def rate_driver(
        self,
        customer_user_id: str,
        ride_id: str,
        rating: int,
        feedback: Optional[str] = None
    ) -> Dict[str, Any]:
        if rating < 1 or rating > 5:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Rating must be an integer between 1 and 5.")

        ride = await self.get_ride_by_id(ride_id)
        if ride.status != RideStatus.COMPLETED.value:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only completed journeys can be reviewed.")

        stmt = select(CustomerProfile).where(CustomerProfile.user_id == customer_user_id)
        res = await self.db.execute(stmt)
        customer = res.scalar_one_or_none()
        if not customer or customer.id != ride.customer_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only rate your own journeys.")

        # Check duplicate rating
        stmt_rate = select(DriverRating).where(DriverRating.ride_id == ride.id)
        res_rate = await self.db.execute(stmt_rate)
        if res_rate.scalar_one_or_none():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You have already submitted a review for this journey.")

        driver_rating = DriverRating(
            ride_id=ride.id,
            customer_id=customer.id,
            driver_id=ride.assigned_driver_id,
            rating=rating,
            feedback=feedback
        )
        self.db.add(driver_rating)

        # Update driver average rating
        stmt_drv = select(DriverProfile).where(DriverProfile.id == ride.assigned_driver_id)
        res_drv = await self.db.execute(stmt_drv)
        driver = res_drv.scalar_one_or_none()
        if driver:
            previous_count = int(driver.rating_count or 0)
            previous_average = float(driver.rating_average) if driver.rating_average is not None else 0.0
            new_count = previous_count + 1
            new_avg = ((previous_average * previous_count) + rating) / new_count
            driver.rating_count = new_count
            driver.rating_average = round(new_avg, 2)

        await self.db.commit()
        return {"message": "Thank you for your distinguished review.", "rating": rating}

    async def get_ride_by_id(self, ride_id: str) -> Ride:
        stmt = (
            select(Ride)
            .options(
                joinedload(Ride.driver).joinedload(DriverProfile.user),
                joinedload(Ride.customer).joinedload(CustomerProfile.user)
            )
            .where(Ride.id == ride_id)
        )
        res = await self.db.execute(stmt)
        ride = res.unique().scalar_one_or_none()
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")
        return ride

    async def _get_driver_by_user_id(self, user_id: str) -> DriverProfile:
        stmt = select(DriverProfile).where(DriverProfile.user_id == user_id)
        res = await self.db.execute(stmt)
        driver = res.scalar_one_or_none()
        if not driver:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Driver profile not found.")
        return driver

    async def _broadcast_ride_update(self, ride_id: str, status: str, final_fare_cents: Optional[int] = None):
        try:
            from backend.api.routes.ws import ws_manager
            event_map = {
                RideStatus.REQUESTED.value: "RIDE_REQUESTED",
                RideStatus.ASSIGNED.value: "RIDE_ACCEPTED",
                RideStatus.ARRIVED.value: "DRIVER_ARRIVED",
                RideStatus.IN_PROGRESS.value: "TRIP_STARTED",
                RideStatus.COMPLETED.value: "TRIP_COMPLETED",
                RideStatus.CANCELLED.value: "RIDE_CANCELLED",
            }
            canonical_event = event_map.get(status, f"RIDE_{status}")
            payload_data = {
                "ride_id": ride_id,
                "status": status,
                "final_fare_cents": final_fare_cents
            }
            message = {
                "event_type": canonical_event,
                "status": status,
                "ride_id": ride_id,
                "payload": payload_data
            }
            await ws_manager.broadcast_ride_update(ride_id, message)
        except Exception as ws_err:
            logger.warning("Failed to broadcast ride update (%s) for ride %s: %s", status, ride_id, ws_err)

