import asyncio
import json
import logging
import math
import os
import uuid
import secrets
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, and_
from fastapi import HTTPException, status

from backend.domain.models import (
    User,
    PooledTrip, PooledBooking, PooledTripStop, PassengerOccupancyEvent, PooledTripMessage, SharedRidePreference,
    Ride, FareRule, FareEstimate, CustomerProfile, DriverProfile, VehicleCategory,
    AuditLog
)
from backend.application.services.fare_service import FareService
from backend.application.services.mapbox_modular_services import MapRoutingService
from backend.application.services.vehicle_routing import resolve_vehicle_class
from backend.integrations.maps.provider import RouteDetails

logger = logging.getLogger("backend.pools")

class PoolService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.fare_service = FareService(db)

    async def calculate_shared_fare_estimate(
        self,
        category_id: str,
        pickup_lat: float, pickup_lng: float,
        dest_lat: float, dest_lng: float,
        seats_requested: int = 1
    ) -> Dict[str, Any]:
        """
        Calculates shared fares from the same district-segment solo estimate
        used by private bookings. The shared discount is applied once after the
        route has been priced with every traversed district's tariff.
        """
        if seats_requested < 1 or seats_requested > 4:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Seat reservation must be between 1 and 4 seats."
            )

        category = await self.db.get(VehicleCategory, category_id)
        if not category or not category.is_active:
            raise HTTPException(status_code=404, detail="Shared-ride vehicle category is unavailable.")
        if seats_requested > category.capacity:
            raise HTTPException(status_code=400, detail=f"This vehicle category supports up to {category.capacity} passengers.")

        # The canonical FareService resolves operational coverage, verified road
        # routing, district tariff precedence, tax, fare caps and route snapshots.
        solo_estimate = await self.fare_service.calculate_estimate(
            category_id=category_id,
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            dest_lat=dest_lat,
            dest_lng=dest_lng,
        )
        solo_fare_cents = int(solo_estimate["estimated_fare_cents"])
        route_breakdown = dict(solo_estimate["route_fare_breakdown"])
        discount_pct = float(solo_estimate.get("shared_discount_percentage") or 0.0)
        discount_factor = max(0.0, 1.0 - discount_pct / 100.0)
        seat_multiplier = 1.0 + (seats_requested - 1) * 0.70
        base_shared_cents = round(solo_fare_cents * discount_factor * seat_multiplier)
        minimum_fare_cents = int(route_breakdown.get("minimum_fare_cents") or 0)
        final_shared_fare_cents = max(base_shared_cents, minimum_fare_cents)
        savings_cents = max(0, (solo_fare_cents * seats_requested) - final_shared_fare_cents)

        # Keep one canonical estimate row and update it to the shared payable
        # amount; the immutable route breakdown retains the solo route charge
        # and adds the shared allocation used to settle this estimate.
        estimate_id = solo_estimate["estimate_id"]
        estimate = await self.db.get(FareEstimate, estimate_id)
        if not estimate:
            raise HTTPException(status_code=409, detail="The canonical solo fare estimate could not be loaded for shared pricing.")
        route_breakdown["solo_estimated_fare_cents"] = solo_fare_cents
        route_breakdown["shared_discount_percentage"] = discount_pct
        route_breakdown["seats_requested"] = seats_requested
        route_breakdown["seat_multiplier"] = seat_multiplier
        route_breakdown["shared_fare_cents"] = final_shared_fare_cents
        route_breakdown["shared_savings_cents"] = savings_cents
        route_breakdown["estimated_fare_cents"] = final_shared_fare_cents
        estimate.estimated_fare_cents = final_shared_fare_cents
        estimate.route_fare_breakdown_json = json.dumps(
            route_breakdown, ensure_ascii=False, separators=(",", ":")
        )
        await self.db.commit()
        await self.db.refresh(estimate)

        return {
            "estimate_id": estimate.id,
            "fare_rule_id": solo_estimate["fare_rule_id"],
            "pricing_policy_version": solo_estimate["fare_rule_version"],
            "category_id": category_id,
            "is_shared": True,
            "seats_requested": seats_requested,
            "distance_km": solo_estimate["distance_km"],
            "estimated_duration_minutes": solo_estimate["estimated_duration_minutes"],
            "solo_fare_cents": solo_fare_cents,
            "shared_fare_cents": final_shared_fare_cents,
            "shared_discount_percentage": discount_pct,
            "surge_multiplier": solo_estimate["surge_multiplier"],
            "savings_cents": savings_cents,
            "guest_savings_cents": savings_cents,
            "total_payable_cents": final_shared_fare_cents,
            "solo_fare_per_seat_cents": solo_fare_cents,
            "reservation_expires_in_seconds": 900,
            "fare_allocation": {
                "solo_fare_cents": solo_fare_cents,
                "shared_discount_percentage": discount_pct,
                "seat_multiplier": seat_multiplier,
                "shared_fare_cents": final_shared_fare_cents,
                "savings_cents": savings_cents,
                "route_fare_breakdown": route_breakdown,
            },
            "currency": "INR",
            "expires_at": estimate.expires_at.isoformat(),
            "route_polyline": solo_estimate["route_polyline"],
        }

    async def find_route_matches(
        self,
        category_id: str,
        pickup_lat: float, pickup_lng: float,
        dest_lat: float, dest_lng: float,
        seats_requested: int = 1,
        max_detour_km: float = 5.0
    ) -> Dict[str, Any]:
        """
        Evaluates candidate pooled trips for route deviation, additional detour distance,
        capacity constraints, and returns eligible trips or explainable rejection reasons.
        Does not leak sensitive customer data.
        """
        # Only not-yet-departed pools accept new matches. Stable creation ordering
        # ensures equal-detour requests do not continually favor the newest pool.
        category = await self.db.get(VehicleCategory, category_id)
        if not category or not category.is_active:
            raise HTTPException(status_code=404, detail="Shared-ride vehicle category is unavailable.")
        from backend.application.services.service_area_service import ServiceAreaService
        service_area = await ServiceAreaService(self.db).resolve_route(pickup_lat, pickup_lng, dest_lat, dest_lng)
        if seats_requested < 1 or seats_requested > category.capacity:
            raise HTTPException(status_code=400, detail=f"Requested seats exceed this category's passenger capacity ({category.capacity}).")
        stmt = select(PooledTrip).where(
            PooledTrip.vehicle_category_id == category_id,
            PooledTrip.service_area_id == service_area.id,
            PooledTrip.status == "OPEN"
        ).order_by(PooledTrip.created_at.asc(), PooledTrip.id.asc())
        res = await self.db.execute(stmt)
        candidate_trips = res.scalars().all()

        eligible_candidates: List[Dict[str, Any]] = []
        rejection_logs: List[Dict[str, Any]] = []

        seat_eligible_trips = [
            trip for trip in candidate_trips
            if (trip.max_seats - trip.reserved_seats) >= seats_requested
        ]
        stops_by_trip: Dict[str, List[PooledTripStop]] = {}
        if seat_eligible_trips:
            trip_ids = [trip.id for trip in seat_eligible_trips]
            stops_stmt = (
                select(PooledTripStop)
                .where(
                    PooledTripStop.pooled_trip_id.in_(trip_ids),
                    PooledTripStop.status != "SKIPPED",
                )
                .order_by(PooledTripStop.pooled_trip_id.asc(), PooledTripStop.sequence_order.asc())
            )
            stops_res = await self.db.execute(stops_stmt)
            for stop in stops_res.scalars().all():
                stops_by_trip.setdefault(stop.pooled_trip_id, []).append(stop)

        sem = asyncio.Semaphore(5)
        vehicle_class = resolve_vehicle_class(f"{category.code} {category.name}")
        expected_provider = f"VALHALLA_OSM_{vehicle_class.upper()}"

        async def _bounded_get_route(lat1: float, lng1: float, lat2: float, lng2: float) -> RouteDetails:
            async with sem:
                result = await MapRoutingService().calculate_route(
                    origin=(lat1, lng1),
                    destination=(lat2, lng2),
                    alternatives=False,
                    allow_estimated_fallback=False,
                    vehicle_class=vehicle_class,
                )
                points = result.get("points") if isinstance(result, dict) else None
                if (
                    not isinstance(result, dict)
                    or result.get("success") is not True
                    or result.get("provider") != expected_provider
                    or not isinstance(points, list)
                    or len(points) < 2
                ):
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="Vehicle-aware OSM routing is unavailable for shared-pool matching.",
                    )
                return RouteDetails(
                    distance_km=float(result.get("distance_km") or 0.0),
                    duration_minutes=float(result.get("duration_minutes") or 0.0),
                    polyline=str(result.get("polyline") or ""),
                    provider=expected_provider,
                    traffic_aware=False,
                    route_label=str(result.get("route_label") or "Verified vehicle-access route"),
                    points=points,
                    steps=result.get("steps") if isinstance(result.get("steps"), list) else [],
                )

        route_tasks = []
        trips_needing_routes: List[PooledTrip] = []
        for trip in seat_eligible_trips:
            existing_stops = stops_by_trip.get(trip.id, [])
            if existing_stops:
                first_stop = existing_stops[0]
                last_stop = existing_stops[-1]
                trips_needing_routes.append(trip)
                route_tasks.append(_bounded_get_route(first_stop.latitude, first_stop.longitude, pickup_lat, pickup_lng))
                route_tasks.append(_bounded_get_route(dest_lat, dest_lng, last_stop.latitude, last_stop.longitude))

        direct_route_task = _bounded_get_route(pickup_lat, pickup_lng, dest_lat, dest_lng)
        gathered = await asyncio.gather(direct_route_task, *route_tasks)
        direct_route = gathered[0]
        route_results = gathered[1:]
        direct_dist = direct_route.distance_km

        trip_legs: Dict[str, Tuple[Any, Any]] = {}
        for idx, trip in enumerate(trips_needing_routes):
            trip_legs[trip.id] = (route_results[idx * 2], route_results[idx * 2 + 1])

        for trip in candidate_trips:
            trip_remaining_seats = trip.max_seats - trip.reserved_seats
            if trip_remaining_seats < seats_requested:
                rejection_logs.append({
                    "trip_id": trip.id,
                    "reason_code": "INSUFFICIENT_SEATS",
                    "explanation": f"Trip has {trip_remaining_seats} seats remaining; {seats_requested} requested."
                })
                continue

            existing_stops = stops_by_trip.get(trip.id, [])
            if not existing_stops:
                # Open trip with no stops yet
                eligible_candidates.append({
                    "trip_id": trip.id,
                    "detour_km": 0.0,
                    "pickup_eta_minutes": 3.0,
                    "available_seats": trip_remaining_seats,
                    "driver_assigned": trip.driver_id is not None,
                    "created_at": trip.created_at.isoformat() if trip.created_at else ""
                })
                continue

            # Heuristic detour calculation:
            # Distance from first stop to new pickup, and from new dropoff to last stop
            leg1, leg2 = trip_legs[trip.id]

            # Detour estimate
            detour_km = round(max(0.0, (leg1.distance_km + leg2.distance_km) - (direct_dist * 0.5)), 2)

            if detour_km > max_detour_km:
                rejection_logs.append({
                    "trip_id": trip.id,
                    "reason_code": "EXCESSIVE_DETOUR",
                    "explanation": f"Detour of {detour_km} km exceeds maximum permitted threshold of {max_detour_km} km."
                })
                continue

            pickup_eta = round(max(2.0, leg1.duration_minutes), 1)
            eligible_candidates.append({
                "trip_id": trip.id,
                "detour_km": detour_km,
                "pickup_eta_minutes": pickup_eta,
                "available_seats": trip_remaining_seats,
                "driver_assigned": trip.driver_id is not None,
                "created_at": trip.created_at.isoformat() if trip.created_at else ""
            })

        # Rank eligible candidates by least detour distance
        eligible_candidates.sort(key=lambda c: (c["detour_km"], c["created_at"], c["trip_id"]))

        return {
            "matches_found": len(eligible_candidates),
            "candidates": eligible_candidates,
            "rejections_evaluated": len(rejection_logs),
            "rejection_reasons": rejection_logs,
            "fairness_policy": "Eligible pools rank by lowest detour, then oldest open pool, then stable trip-id tie break.",
            "maximum_detour_km": max_detour_km,
        }

    async def book_shared_ride(
        self,
        customer_user_id: str,
        category_id: str,
        estimate_id: str,
        pickup_address: str,
        pickup_lat: float, pickup_lng: float,
        dest_address: str,
        dest_lat: float, dest_lng: float,
        seats_reserved: int = 1,
        target_pooled_trip_id: Optional[str] = None,
        fallback_policy: str = "FAIL",  # CREATE_NEW_POOL, FAIL
        share_stop_details_with_co_passengers: bool = False,
        maximum_detour_km: float = 5.0,
    ) -> Dict[str, Any]:
        """
        Atomically books a shared ride, performs capacity validation, seat reservation,
        deterministic fare allocation, and records occupancy event.
        Guarantees that capacity cannot be exceeded and prevents silent conversion to private ride.
        """
        # Validate customer profile
        cust_stmt = select(CustomerProfile).where(CustomerProfile.user_id == customer_user_id)
        cust_res = await self.db.execute(cust_stmt)
        customer = cust_res.scalars().first()
        if not customer:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer profile not found.")

        # Validate estimate
        est_stmt = select(FareEstimate).where(FareEstimate.id == estimate_id)
        est_res = await self.db.execute(est_stmt)
        estimate = est_res.scalars().first()
        if not estimate:
            raise HTTPException(status_code=404, detail="Fare estimate not found. Recalculate the shared fare.")
        exp = estimate.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="Fare estimate has expired. Please recalculate.")
        from backend.application.services.service_area_service import ServiceAreaService
        service_area = await ServiceAreaService(self.db).resolve_route(
            pickup_lat, pickup_lng, dest_lat, dest_lng, lock_for_booking=True
        )
        if any(abs(actual - quoted) > 0.0005 for actual, quoted in (
            (pickup_lat, estimate.pickup_latitude), (pickup_lng, estimate.pickup_longitude),
            (dest_lat, estimate.destination_latitude), (dest_lng, estimate.destination_longitude),
        )):
            raise HTTPException(status_code=409, detail="Shared booking coordinates differ from the persisted fare estimate. Recalculate the fare.")

        # Validate fare rule
        rule_stmt = select(FareRule).where(FareRule.id == estimate.fare_rule_id)
        rule_res = await self.db.execute(rule_stmt)
        fare_rule = rule_res.scalars().first()
        if not fare_rule:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fare rule not found.")
        category = await self.db.get(VehicleCategory, category_id)
        if not category or not category.is_active or estimate.category_id != category_id:
            raise HTTPException(status_code=409, detail="The estimated vehicle category is no longer eligible for shared rides.")
        if seats_reserved < 1 or seats_reserved > 4 or seats_reserved > category.capacity:
            raise HTTPException(status_code=400, detail=f"Requested seats exceed this category's passenger capacity ({category.capacity}).")

        # Re-evaluate route compatibility on the server at commit time; the client
        # cannot force an unrelated pool by supplying an arbitrary trip id.
        pool_matches = await self.find_route_matches(
            category_id=category_id, pickup_lat=pickup_lat, pickup_lng=pickup_lng,
            dest_lat=dest_lat, dest_lng=dest_lng, seats_requested=seats_reserved,
            max_detour_km=maximum_detour_km,
        )
        compatible_ids = [str(item["trip_id"]) for item in pool_matches["candidates"]]
        if target_pooled_trip_id and target_pooled_trip_id not in compatible_ids and fallback_policy != "CREATE_NEW_POOL":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The selected pool no longer meets route, detour or seat requirements. Refresh matches or explicitly allow another pool.")
        ordered_ids = ([target_pooled_trip_id] if target_pooled_trip_id in compatible_ids else []) + [item for item in compatible_ids if item != target_pooled_trip_id]
        pooled_trip: Optional[PooledTrip] = None
        for candidate_id in ordered_ids:
            trip_stmt = select(PooledTrip).where(
                PooledTrip.id == candidate_id,
                PooledTrip.vehicle_category_id == category_id,
                PooledTrip.status == "OPEN",
                PooledTrip.max_seats <= category.capacity,
                (PooledTrip.max_seats - PooledTrip.reserved_seats) >= seats_reserved,
            ).with_for_update()
            candidate = (await self.db.execute(trip_stmt)).scalars().first()
            if candidate:
                pooled_trip = candidate
                break

        if not pooled_trip:
            if fallback_policy != "CREATE_NEW_POOL":
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No compatible open pool is available. Explicitly allow a new shared pool or refresh matches.")
            # Create a new PooledTrip
            pooled_trip = PooledTrip(
                vehicle_category_id=category_id,
                service_area_id=service_area.id,
                status="OPEN",
                max_seats=category.capacity,
                reserved_seats=0,
                current_occupancy=0,
                pricing_policy_version=fare_rule.version
            )
            self.db.add(pooled_trip)
            await self.db.flush()

        # Capacity check invariant
        if pooled_trip.reserved_seats + seats_reserved > pooled_trip.max_seats:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Capacity exceeded: Requested {seats_reserved} seats but only {pooled_trip.max_seats - pooled_trip.reserved_seats} available."
            )

        # Allocate the canonical route snapshot; never recompute cross-district
        # distance/time from the pickup district's rate alone.
        total_fare_cents = estimate.estimated_fare_cents
        route_fare_breakdown = (
            json.loads(estimate.route_fare_breakdown_json)
            if estimate.route_fare_breakdown_json else {}
        )
        solo_fare_cents = int(
            route_fare_breakdown.get("solo_estimated_fare_cents")
            or total_fare_cents
        )
        solo_per_seat_cents = solo_fare_cents
        savings_cents = max(0, solo_fare_cents * seats_reserved - total_fare_cents)
        discount_percentage = float(
            route_fare_breakdown.get(
                "shared_discount_percentage",
                getattr(fare_rule, "shared_discount_percentage", 25.0),
            )
        )
        discount_factor = max(0.0, 1.0 - discount_percentage / 100.0)
        pickup_base_fare_cents = int(
            route_fare_breakdown.get("pickup_base_fare_cents", fare_rule.base_fare_cents)
        )
        base_split_cents = round(pickup_base_fare_cents * discount_factor)
        distance_time_cents = max(0, total_fare_cents - base_split_cents)

        from backend.application.services.commission_service import CommissionService
        snap = await CommissionService.calculate_for_ride(
            self.db,
            gross_cents=total_fare_cents,
            category_id=getattr(fare_rule, "category_id", None),
            calculation_basis="POOL_BOOKING",
        )
        platform_commission_cents = snap.commission_cents
        driver_earnings_cents = snap.net_cents

        # Generate OTP
        start_otp = "".join([str(secrets.randbelow(10)) for _ in range(6)])

        # Create Ride
        ride = Ride(
            customer_id=customer.id,
            vehicle_category_id=category_id,
            fare_rule_id=fare_rule.id,
            service_area_id=service_area.id,
            status="REQUESTED",
            pickup_address=pickup_address,
            pickup_latitude=pickup_lat,
            pickup_longitude=pickup_lng,
            destination_address=dest_address,
            destination_latitude=dest_lat,
            destination_longitude=dest_lng,
            start_otp=start_otp,
            estimated_distance_km=estimate.distance_km,
            estimated_duration_minutes=estimate.estimated_duration_minutes,
            estimated_fare_cents=total_fare_cents,
            route_fare_breakdown_json=estimate.route_fare_breakdown_json,
            final_fare_cents=total_fare_cents,
            payment_method=customer.preferred_payment_method,
            is_shared=True,
            seats_booked=seats_reserved,
            pooled_trip_id=pooled_trip.id
        )
        self.db.add(ride)
        await self.db.flush()

        # Create PooledBooking
        booking = PooledBooking(
            pooled_trip_id=pooled_trip.id,
            ride_id=ride.id,
            customer_id=customer.id,
            seats_reserved=seats_reserved,
            booking_status="CONFIRMED",
            allocated_fare_cents=total_fare_cents,
            base_fare_split_cents=base_split_cents,
            distance_time_fare_cents=distance_time_cents,
            discount_cents=savings_cents,
            driver_earnings_cents=driver_earnings_cents,
            platform_commission_cents=platform_commission_cents,
            pickup_eta_minutes=5.0,
            share_stop_details_with_co_passengers=share_stop_details_with_co_passengers
        )
        self.db.add(booking)
        await self.db.flush()

        # Update PooledTrip state
        old_reserved = pooled_trip.reserved_seats
        pooled_trip.reserved_seats += seats_reserved
        if pooled_trip.reserved_seats >= pooled_trip.max_seats:
            pooled_trip.status = "FULL"

        # Create stops for this booking
        # Determine sequence order based on existing stops
        stops_count_stmt = select(PooledTripStop).where(PooledTripStop.pooled_trip_id == pooled_trip.id)
        stops_count_res = await self.db.execute(stops_count_stmt)
        curr_stops_count = len(stops_count_res.scalars().all())

        pickup_stop = PooledTripStop(
            pooled_trip_id=pooled_trip.id,
            booking_id=booking.id,
            stop_type="PICKUP",
            sequence_order=curr_stops_count + 1,
            address=pickup_address,
            latitude=pickup_lat,
            longitude=pickup_lng,
            status="SCHEDULED"
        )
        dropoff_stop = PooledTripStop(
            pooled_trip_id=pooled_trip.id,
            booking_id=booking.id,
            stop_type="DROPOFF",
            sequence_order=curr_stops_count + 2,
            address=dest_address,
            latitude=dest_lat,
            longitude=dest_lng,
            status="SCHEDULED"
        )
        self.db.add(pickup_stop)
        self.db.add(dropoff_stop)

        # Record occupancy audit event
        occupancy_event = PassengerOccupancyEvent(
            pooled_trip_id=pooled_trip.id,
            booking_id=booking.id,
            event_type="SEATS_RESERVED",
            occupancy_before=old_reserved,
            occupancy_after=pooled_trip.reserved_seats,
            actor_id=customer_user_id,
            notes=f"Reserved {seats_reserved} seats for ride {ride.id}"
        )
        self.db.add(occupancy_event)

        # Record system audit log
        audit_log = AuditLog(
            actor_id=customer_user_id,
            actor_role="customer",
            action="POOL_SEAT_RESERVE",
            target_resource="pooled_bookings",
            target_id=booking.id,
            status="SUCCESS",
            metadata_json=f'{{"trip_id": "{pooled_trip.id}", "seats": {seats_reserved}, "fare_cents": {total_fare_cents}}}'
        )
        self.db.add(audit_log)

        await self.db.commit()
        await self.db.refresh(ride)
        await self.db.refresh(booking)
        await self.db.refresh(pooled_trip)

        # Trigger driver dispatch if the pooled trip does not already have an assigned driver
        existing_driver_id = pooled_trip.driver_id
        if not existing_driver_id:
            existing_driver_id = (
                await self.db.execute(
                    select(Ride.assigned_driver_id)
                    .where(
                        Ride.pooled_trip_id == pooled_trip.id,
                        Ride.assigned_driver_id.is_not(None),
                        Ride.status.in_(["ASSIGNED", "ARRIVED", "IN_PROGRESS", "PAUSED"]),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()

        if existing_driver_id is None:
            await self._notify_drivers_for_dispatch(ride)
            from backend.application.services.ride_service import RideService
            RideService.schedule_background_dispatch(ride.id)

        return {
            "id": pooled_trip.id,
            "ride_id": ride.id,
            "pooled_trip_id": pooled_trip.id,
            "booking_id": booking.id,
            "seats_reserved": seats_reserved,
            "total_trip_reserved_seats": pooled_trip.reserved_seats,
            "trip_max_seats": pooled_trip.max_seats,
            "allocated_fare_cents": booking.allocated_fare_cents,
            "driver_earnings_cents": booking.driver_earnings_cents,
            "platform_commission_cents": booking.platform_commission_cents,
            "discount_cents": booking.discount_cents,
            "pickup_eta_minutes": booking.pickup_eta_minutes,
            "start_otp": start_otp,
            "status": pooled_trip.status,
            "trip_status": pooled_trip.status,
            "shared_fare_explanation": {
                "solo_fare_per_seat_cents": solo_per_seat_cents,
                "seats_reserved": seats_reserved,
                "shared_discount_cents": booking.discount_cents,
                "allocated_fare_cents": booking.allocated_fare_cents,
                "driver_earnings_cents": booking.driver_earnings_cents,
                "platform_commission_cents": booking.platform_commission_cents,
                "conservation_verified": booking.allocated_fare_cents == booking.driver_earnings_cents + booking.platform_commission_cents,
            }
        }

    async def _notify_drivers_for_dispatch(self, ride: Ride) -> None:
        """Persist dispatch wake-up notices and send WebSocket hints to nearby online drivers."""
        scoped_rows: List[Tuple[str, str]] = []
        try:
            from backend.domain.models import (
                DriverAvailability, DriverServiceAreaAssignment, Notification
            )
            from backend.application.services.h3_geospatial_service import h3_service
            from backend.application.services.live_location_service import LiveLocationService

            nearby_driver_ids: List[str] = []
            pickup_cell = h3_service.get_h3_cell(ride.pickup_latitude, ride.pickup_longitude)
            if pickup_cell:
                target_cells = h3_service.get_h3_disk(pickup_cell, k=3)
                nearby_driver_ids = list(await LiveLocationService(self.db).get_drivers_in_cells(target_cells))

            def _scoped_query(filter_driver_ids: Optional[List[str]] = None):
                stmt = (
                    select(DriverProfile.id, DriverProfile.user_id)
                    .join(DriverAvailability, DriverAvailability.driver_id == DriverProfile.id)
                )
                if ride.service_area_id:
                    stmt = stmt.join(
                        DriverServiceAreaAssignment,
                        and_(
                            DriverServiceAreaAssignment.driver_id == DriverProfile.id,
                            DriverServiceAreaAssignment.service_area_id == ride.service_area_id,
                            DriverServiceAreaAssignment.is_active.is_(True),
                        ),
                    )
                stmt = stmt.where(DriverAvailability.is_online.is_(True))
                if filter_driver_ids is not None:
                    stmt = stmt.where(DriverProfile.id.in_(filter_driver_ids))
                return stmt.distinct()

            if nearby_driver_ids:
                scoped_rows = list((await self.db.execute(_scoped_query(nearby_driver_ids))).all())
            if not scoped_rows:
                scoped_rows = list((await self.db.execute(_scoped_query(None))).all())

            scoped_user_ids = sorted({uid for _, uid in scoped_rows if uid})
            for driver_user_id in scoped_user_ids:
                self.db.add(Notification(
                    user_id=driver_user_id,
                    title="New dispatch activity",
                    body="Open the driver app to check for matching offers.",
                    event_type="DISPATCH_REFRESH",
                    data_json=json.dumps({"type": "DISPATCH_REFRESH"}),
                    dedupe_key=f"dispatch-refresh:{ride.id}:{driver_user_id}",
                    delivery_status="QUEUED",
                ))
            if scoped_user_ids:
                await self.db.commit()
        except Exception as exc:
            logger.warning("Failed to queue pool dispatch refresh notices for ride %s: %s", ride.id, exc)
            await self.db.rollback()

        try:
            from backend.api.routes.ws import ws_manager
            ts = ride.requested_at.isoformat() if ride.requested_at else datetime.now(timezone.utc).isoformat()
            dispatch_ws = {"type": "DISPATCH_REFRESH", "timestamp": ts}
            for did, uid in scoped_rows:
                for target_key in (uid, did):
                    if target_key and target_key in ws_manager.driver_channels:
                        await ws_manager.dispatch_to_driver(target_key, dispatch_ws)
                        break
        except Exception:
            pass

    @staticmethod
    async def _background_dispatch(ride_id: str) -> None:
        """Delegates background pool dispatch to RideService._background_dispatch for shared failure tracking."""
        from backend.application.services.ride_service import RideService
        await RideService._background_dispatch(ride_id)

    async def update_passenger_occupancy(
        self,
        booking_id: str,
        event_type: str,  # BOARDED, ALIGHTED, NO_SHOW, CANCELLED
        actor_id: str,
        actor_role: str = "driver"
    ) -> Dict[str, Any]:
        """
        Updates passenger occupancy lifecycle state, prevents exceeding capacity,
        and logs immutable PassengerOccupancyEvent.
        """
        valid_events = ["BOARDED", "ALIGHTED", "NO_SHOW", "CANCELLED"]
        if event_type not in valid_events:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid occupancy event '{event_type}'. Valid events: {valid_events}"
            )

        b_stmt = select(PooledBooking).where(PooledBooking.id == booking_id).with_for_update()
        b_res = await self.db.execute(b_stmt)
        booking = b_res.scalars().first()
        if not booking:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pooled booking not found.")

        t_stmt = select(PooledTrip).where(PooledTrip.id == booking.pooled_trip_id).with_for_update()
        t_res = await self.db.execute(t_stmt)
        trip = t_res.scalars().first()
        if not trip:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pooled trip not found.")

        occ_before = trip.current_occupancy
        seats = booking.seats_reserved

        if event_type == "BOARDED":
            if booking.booking_status != "CONFIRMED":
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Cannot board a booking in {booking.booking_status} state.")
            if trip.current_occupancy + seats > trip.max_seats:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot board: current occupancy ({trip.current_occupancy}) + seats ({seats}) exceeds vehicle capacity ({trip.max_seats})."
                )
            trip.current_occupancy += seats
            booking.booking_status = "BOARDED"

        elif event_type == "ALIGHTED":
            if booking.booking_status != "BOARDED":
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Passenger must be BOARDED before ALIGHTED.")
            trip.current_occupancy = max(0, trip.current_occupancy - seats)
            trip.reserved_seats = max(0, trip.reserved_seats - seats)
            booking.booking_status = "COMPLETED"

        elif event_type in ["NO_SHOW", "CANCELLED"]:
            if booking.booking_status != "CONFIRMED":
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Cannot record {event_type.lower()} for a booking in {booking.booking_status} state.")
            if booking.booking_status == "BOARDED":
                trip.current_occupancy = max(0, trip.current_occupancy - seats)
            trip.reserved_seats = max(0, trip.reserved_seats - seats)
            booking.booking_status = event_type
            if trip.status == "FULL":
                trip.status = "ACTIVE" if trip.current_occupancy > 0 else "OPEN"

        # Check if trip completed
        if event_type == "ALIGHTED" and trip.reserved_seats == 0:
            trip.status = "COMPLETED"

        occ_after = trip.current_occupancy

        # Record event
        occ_event = PassengerOccupancyEvent(
            pooled_trip_id=trip.id,
            booking_id=booking.id,
            event_type=event_type,
            occupancy_before=occ_before,
            occupancy_after=occ_after,
            actor_id=actor_id,
            notes=f"Passenger status transition to {event_type} by {actor_role}"
        )
        self.db.add(occ_event)

        # Audit log
        audit = AuditLog(
            actor_id=actor_id,
            actor_role=actor_role,
            action=f"POOL_PASSENGER_{event_type}",
            target_resource="pooled_bookings",
            target_id=booking.id,
            status="SUCCESS",
            metadata_json=f'{{"trip_id": "{trip.id}", "occ_before": {occ_before}, "occ_after": {occ_after}}}'
        )
        self.db.add(audit)

        await self.db.commit()
        await self.db.refresh(booking)
        await self.db.refresh(trip)

        return {
            "booking_id": booking.id,
            "booking_status": booking.booking_status,
            "trip_id": trip.id,
            "current_occupancy": trip.current_occupancy,
            "reserved_seats": trip.reserved_seats,
            "max_seats": trip.max_seats,
            "event_type": event_type,
            "trip_status": trip.status
        }

    async def _authorize_trip(self, trip: PooledTrip, current_user: User) -> Optional[PooledBooking]:
        role = (current_user.role or "").lower()
        if role == "admin":
            return None
        if role == "customer":
            profile = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == current_user.id))).scalar_one_or_none()
            if not profile:
                raise HTTPException(status_code=403, detail="Shared trip participant access required.")
            booking = (await self.db.execute(select(PooledBooking).where(PooledBooking.pooled_trip_id == trip.id, PooledBooking.customer_id == profile.id).order_by(PooledBooking.created_at.asc()))).scalars().first()
            if not booking:
                raise HTTPException(status_code=403, detail="Shared trip participant access required.")
            return booking
        if role == "driver":
            profile = (await self.db.execute(select(DriverProfile).where(DriverProfile.user_id == current_user.id))).scalar_one_or_none()
            if not profile:
                raise HTTPException(status_code=403, detail="Shared trip participant access required.")
            assigned_ride = (await self.db.execute(select(Ride.id).where(Ride.pooled_trip_id == trip.id, Ride.assigned_driver_id == profile.id).limit(1))).first()
            if trip.driver_id != profile.id and not assigned_ride:
                raise HTTPException(status_code=403, detail="Shared trip participant access required.")
            return None
        raise HTTPException(status_code=403, detail="Shared trip participant access required.")

    async def get_pooled_trip_details(self, trip_id: str, current_user: Optional[User] = None) -> Dict[str, Any]:
        """
        Retrieves complete operational pooled trip status, current occupancy manifest,
        and scheduled stops.
        """
        trip_stmt = select(PooledTrip).where(PooledTrip.id == trip_id)
        trip_res = await self.db.execute(trip_stmt)
        trip = trip_res.scalars().first()
        if not trip:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pooled trip not found.")

        own_booking = await self._authorize_trip(trip, current_user) if current_user else None

        bookings_stmt = select(PooledBooking).where(PooledBooking.pooled_trip_id == trip_id)
        bookings_res = await self.db.execute(bookings_stmt)
        bookings = bookings_res.scalars().all()

        stops_stmt = select(PooledTripStop).where(
            PooledTripStop.pooled_trip_id == trip_id
        ).order_by(PooledTripStop.sequence_order)
        stops_res = await self.db.execute(stops_stmt)
        stops = stops_res.scalars().all()

        financial_bookings = bookings if current_user and current_user.role.lower() in {"admin", "driver"} else ([own_booking] if own_booking else bookings)
        total_fare_cents = sum(b.allocated_fare_cents for b in financial_bookings if b)
        total_driver_cents = sum(b.driver_earnings_cents for b in financial_bookings if b)
        total_commission_cents = sum(b.platform_commission_cents for b in financial_bookings if b)

        is_driver_or_admin = not current_user or current_user.role.lower() in {"admin", "driver"}

        # Conservation verification
        assert total_fare_cents == total_driver_cents + total_commission_cents, "Monetary conservation invariant violated"

        return {
            "trip_id": trip.id,
            "category_id": trip.vehicle_category_id,
            "driver_id": trip.driver_id if is_driver_or_admin else None,
            "status": trip.status,
            "max_seats": trip.max_seats,
            "reserved_seats": trip.reserved_seats,
            "current_occupancy": trip.current_occupancy,
            "pricing_policy_version": trip.pricing_policy_version,
            "manifest": [
                {
                    "booking_id": b.id if is_driver_or_admin or (own_booking and own_booking.id == b.id) else None,
                    "ride_id": b.ride_id if is_driver_or_admin or (own_booking and own_booking.id == b.id) else None,
                    "customer_id": None,
                    "seats_reserved": b.seats_reserved,
                    "booking_status": b.booking_status,
                    "is_mine": bool(own_booking and own_booking.id == b.id),
                    "allocated_fare_cents": b.allocated_fare_cents if is_driver_or_admin or (own_booking and own_booking.id == b.id) else None,
                    "driver_earnings_cents": b.driver_earnings_cents if is_driver_or_admin or (own_booking and own_booking.id == b.id) else None,
                    "platform_commission_cents": b.platform_commission_cents if is_driver_or_admin or (own_booking and own_booking.id == b.id) else None
                }
                for b in bookings
            ],
            "stops": [
                {
                    "stop_id": s.id,
                    "booking_id": s.booking_id,
                    "stop_type": s.stop_type,
                    "sequence_order": s.sequence_order,
                    "address": s.address if is_driver_or_admin or not own_booking or own_booking.id == s.booking_id or next((b.share_stop_details_with_co_passengers for b in bookings if b.id == s.booking_id), False) else f"Private {s.stop_type.lower()} stop",
                    "latitude": s.latitude if is_driver_or_admin or not own_booking or own_booking.id == s.booking_id or next((b.share_stop_details_with_co_passengers for b in bookings if b.id == s.booking_id), False) else None,
                    "longitude": s.longitude if is_driver_or_admin or not own_booking or own_booking.id == s.booking_id or next((b.share_stop_details_with_co_passengers for b in bookings if b.id == s.booking_id), False) else None,
                    "status": s.status
                }
                for s in stops
            ],
            "financial_summary": {
                "total_fare_cents": total_fare_cents,
                "total_driver_earnings_cents": total_driver_cents,
                "total_platform_commission_cents": total_commission_cents,
                "conservation_verified": True
            }
        }

    async def get_seat_availability(self, trip_id: str) -> Dict[str, Any]:
        trip = await self.db.get(PooledTrip, trip_id)
        if not trip:
            raise HTTPException(status_code=404, detail="Shared pool is no longer available.")
        return {
            "trip_id": trip.id,
            "status": trip.status,
            "max_seats": trip.max_seats,
            "reserved_seats": trip.reserved_seats,
            "available_seats": max(0, trip.max_seats - trip.reserved_seats),
            "refreshed_at": datetime.now(timezone.utc).isoformat(),
            "accepting_matches": trip.status == "OPEN",
        }

    async def get_customer_detour_preference(self, current_user: User) -> Dict[str, Any]:
        profile = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == current_user.id))).scalar_one_or_none()
        if not profile:
            raise HTTPException(status_code=404, detail="Customer profile not found.")
        preference = (await self.db.execute(select(SharedRidePreference).where(SharedRidePreference.customer_id == profile.id))).scalar_one_or_none()
        return {"maximum_detour_km": preference.maximum_detour_km if preference else 5.0}

    async def set_customer_detour_preference(self, current_user: User, maximum_detour_km: float) -> Dict[str, Any]:
        profile = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == current_user.id))).scalar_one_or_none()
        if not profile:
            raise HTTPException(status_code=404, detail="Customer profile not found.")
        preference = (await self.db.execute(select(SharedRidePreference).where(SharedRidePreference.customer_id == profile.id).with_for_update())).scalar_one_or_none()
        if preference:
            preference.maximum_detour_km = maximum_detour_km
        else:
            preference = SharedRidePreference(customer_id=profile.id, maximum_detour_km=maximum_detour_km)
            self.db.add(preference)
        await self.db.commit()
        return {"maximum_detour_km": preference.maximum_detour_km, "updated_at": preference.updated_at.isoformat() if preference.updated_at else None}

    async def get_shared_trip_for_ride(self, ride_id: str, current_user: User) -> Dict[str, Any]:
        ride = await self.db.get(Ride, ride_id)
        if not ride or not ride.pooled_trip_id:
            raise HTTPException(status_code=404, detail="Shared trip was not found for this ride.")
        if current_user.role.lower() == "customer":
            profile = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == current_user.id))).scalar_one_or_none()
            if not profile or not (await self.db.execute(select(PooledBooking.id).where(PooledBooking.ride_id == ride.id, PooledBooking.customer_id == profile.id))).first():
                raise HTTPException(status_code=403, detail="Ride participant access required.")
        elif current_user.role.lower() == "driver":
            profile = (await self.db.execute(select(DriverProfile).where(DriverProfile.user_id == current_user.id))).scalar_one_or_none()
            if not profile or ride.assigned_driver_id != profile.id:
                raise HTTPException(status_code=403, detail="Ride participant access required.")
        details = await self.get_pooled_trip_details(ride.pooled_trip_id, current_user)
        own = next((row for row in details["manifest"] if row.get("ride_id") == ride_id), None)
        details["own_booking_id"] = own.get("booking_id") if own else None
        details["ride_id"] = ride_id
        return details

    async def list_trip_messages(self, trip_id: str, current_user: User) -> List[Dict[str, Any]]:
        trip = await self.db.get(PooledTrip, trip_id)
        if not trip:
            raise HTTPException(status_code=404, detail="Shared trip not found.")
        await self._authorize_trip(trip, current_user)
        rows = (await self.db.execute(select(PooledTripMessage).where(PooledTripMessage.pooled_trip_id == trip_id).order_by(PooledTripMessage.created_at.desc()).limit(100))).scalars().all()
        return [{"id": m.id, "sender": "You" if m.sender_user_id == current_user.id else ("Chauffeur" if m.sender_role.lower() == "driver" else "Passenger"), "message": m.message, "created_at": m.created_at.isoformat() if m.created_at else None} for m in reversed(rows)]

    async def send_trip_message(self, trip_id: str, current_user: User, message: str) -> Dict[str, Any]:
        trip = await self.db.get(PooledTrip, trip_id)
        if not trip:
            raise HTTPException(status_code=404, detail="Shared trip not found.")
        own_booking = await self._authorize_trip(trip, current_user)
        clean_message = message.strip()
        if len(clean_message) < 1 or len(clean_message) > 1000:
            raise HTTPException(status_code=400, detail="Message must contain 1 to 1000 characters.")
        row = PooledTripMessage(pooled_trip_id=trip_id, booking_id=own_booking.id if own_booking else None, sender_user_id=current_user.id, sender_role=current_user.role.upper(), message=clean_message)
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        return {"id": row.id, "sender": "You", "message": row.message, "created_at": row.created_at.isoformat()}

    async def cancel_customer_booking(self, booking_id: str, current_user: User) -> Dict[str, Any]:
        profile = (await self.db.execute(select(CustomerProfile).where(CustomerProfile.user_id == current_user.id))).scalar_one_or_none()
        if not profile:
            raise HTTPException(status_code=404, detail="Customer profile not found.")
        booking = (await self.db.execute(select(PooledBooking).where(PooledBooking.id == booking_id).with_for_update())).scalars().first()
        if not booking or booking.customer_id != profile.id:
            raise HTTPException(status_code=404, detail="Shared booking not found.")
        if booking.booking_status != "CONFIRMED":
            raise HTTPException(status_code=409, detail=f"This booking cannot be cancelled from {booking.booking_status} status.")
        ride = await self.db.get(Ride, booking.ride_id)
        trip = (await self.db.execute(select(PooledTrip).where(PooledTrip.id == booking.pooled_trip_id).with_for_update())).scalars().first()
        if not ride or not trip or ride.status not in {"REQUESTED", "ASSIGNED"}:
            raise HTTPException(status_code=409, detail="Cancellation closes when the shared ride begins.")
        before = trip.current_occupancy
        trip.reserved_seats = max(0, trip.reserved_seats - booking.seats_reserved)
        if booking.booking_status == "BOARDED":
            trip.current_occupancy = max(0, trip.current_occupancy - booking.seats_reserved)
        if trip.status == "FULL":
            trip.status = "ACTIVE" if trip.current_occupancy else "OPEN"
        booking.booking_status = "CANCELLED"
        ride.status = "CANCELLED"
        event = PassengerOccupancyEvent(pooled_trip_id=trip.id, booking_id=booking.id, event_type="CANCELLED", occupancy_before=before, occupancy_after=trip.current_occupancy, actor_id=current_user.id, notes="Customer cancelled before trip start.")
        self.db.add(event)
        self.db.add(AuditLog(actor_id=current_user.id, actor_role="customer", action="POOL_BOOKING_CANCELLED", target_resource="pooled_bookings", target_id=booking.id, status="SUCCESS", metadata_json="{}"))
        await self.db.commit()
        return {"booking_id": booking.id, "booking_status": booking.booking_status, "trip_id": trip.id, "fare_adjustment_cents": 0, "fare_adjustment_status": "NO_ADJUSTMENT_POSTED", "policy": "Cancellation was accepted before trip start. No fare adjustment is posted by this cancellation path."}
