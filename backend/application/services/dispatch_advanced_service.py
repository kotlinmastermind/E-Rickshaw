"""
Advanced Dispatch & Driver Operations Service
Handles:
- Scheduled Rides & Conflict Detection
- Multi-Stop Sequencing & Distance/Fare Recalculation
- Server-authoritative Waiting Timer & Billable Wait Charges
- Opt-in Driver Auto-Accept
- Driver Daily Target verification
- Driver Ratings and Reviews
- Privacy-Preserving Heat Maps
- Route Optimization Heuristics
- Driver Payout Requests
"""
import math
import uuid
from typing import Optional, List, Dict, Any, Tuple
from datetime import datetime, timezone, timedelta
from sqlalchemy import select, func, and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException, status

from backend.domain.models import (
    Ride, RideStop, DriverProfile, DriverAvailability, DriverDailyTarget,
    DriverPayoutRequest, User, CustomerProfile, FareRule, Wallet,
    DriverWallet, DriverLedgerEntry, DriverCommissionSettlement
)
from backend.application.services.wallet_service import WalletService

class DispatchAdvancedService:
    @staticmethod
    async def _resolve_driver_profile(session: AsyncSession, driver_id_or_user_id: str) -> Optional[DriverProfile]:
        stmt = select(DriverProfile).where(
            or_(DriverProfile.id == driver_id_or_user_id, DriverProfile.user_id == driver_id_or_user_id)
        )
        res = await session.execute(stmt)
        return res.scalars().first()

    # ---------------- SCHEDULED RIDES ----------------
    @staticmethod
    def validate_schedule_window(scheduled_time: datetime) -> None:
        now = datetime.now(timezone.utc)
        sched_tz = scheduled_time if scheduled_time.tzinfo else scheduled_time.replace(tzinfo=timezone.utc)
        min_lead_time = now + timedelta(minutes=30)
        max_lead_time = now + timedelta(days=7)

        if sched_tz < min_lead_time:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Scheduled rides must be booked at least 30 minutes in advance"
            )
        if sched_tz > max_lead_time:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Scheduled rides cannot be booked more than 7 days in advance"
            )

    @staticmethod
    async def get_driver_scheduled_opportunities(
        session: AsyncSession,
        driver_id_or_user_id: str
    ) -> List[Ride]:
        now = datetime.now(timezone.utc)
        stmt = (
            select(Ride)
            .where(
                Ride.is_scheduled == True,
                Ride.assigned_driver_id == None,
                Ride.status == "REQUESTED",
                Ride.scheduled_pickup_time > now
            )
            .order_by(Ride.scheduled_pickup_time.asc())
        )
        res = await session.execute(stmt)
        return list(res.scalars().all())

    @staticmethod
    async def driver_reserve_scheduled_ride(
        session: AsyncSession,
        driver_id_or_user_id: str,
        ride_id: str
    ) -> Ride:
        ride = await session.get(Ride, ride_id)
        if not ride or not ride.is_scheduled:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scheduled ride not found")

        if ride.assigned_driver_id is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This scheduled ride has already been reserved")

        driver_prof = await DispatchAdvancedService._resolve_driver_profile(session, driver_id_or_user_id)
        drv_id = driver_prof.id if driver_prof else driver_id_or_user_id
        if not ride.service_area_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Scheduled ride has no validated operational service area.")
        from backend.application.services.service_area_service import ServiceAreaService
        service_areas = ServiceAreaService(session)
        resolved_area = await service_areas.resolve_route(
            ride.pickup_latitude, ride.pickup_longitude,
            ride.destination_latitude, ride.destination_longitude,
        )
        if resolved_area.id != ride.service_area_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Scheduled ride service area no longer matches its route.")
        await service_areas.require_driver_assignment(drv_id, ride.service_area_id)

        sched_time = ride.scheduled_pickup_time
        start_conflict = sched_time - timedelta(minutes=60)
        end_conflict = sched_time + timedelta(minutes=60)

        conflict_stmt = select(Ride).where(
            Ride.assigned_driver_id == drv_id,
            Ride.is_scheduled == True,
            Ride.status.in_(["REQUESTED", "ACCEPTED", "CONFIRMED"]),
            Ride.scheduled_pickup_time >= start_conflict,
            Ride.scheduled_pickup_time <= end_conflict
        )
        c_res = await session.execute(conflict_stmt)
        if c_res.scalars().first():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Schedule conflict: You already have another scheduled ride within 60 minutes of this time"
            )

        # Validate that driver's active vehicle category matches the scheduled ride's category
        from backend.domain.models import DriverVehicleAssignment, Vehicle
        stmt_veh = (
            select(Vehicle)
            .join(DriverVehicleAssignment, DriverVehicleAssignment.vehicle_id == Vehicle.id)
            .where(
                DriverVehicleAssignment.driver_id == drv_id,
                DriverVehicleAssignment.is_active.is_(True),
                Vehicle.is_active.is_(True)
            )
        )
        driver_veh = (await session.execute(stmt_veh)).scalars().first()
        if not driver_veh or driver_veh.category_id != ride.vehicle_category_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Driver vehicle category mismatch. Expected category '{ride.vehicle_category_id}', but driver vehicle is '{driver_veh.category_id if driver_veh else None}'."
            )

        ride.assigned_driver_id = drv_id
        ride.vehicle_id = driver_veh.id
        ride.status = "ACCEPTED"
        await session.flush()
        return ride

    # ---------------- MULTI-STOPS ----------------
    @staticmethod
    async def add_intermediate_stop(
        session: AsyncSession,
        ride_id: str,
        customer_id: str,
        address: str,
        lat: float,
        lng: float,
        sequence_order: int
    ) -> RideStop:
        ride = await session.get(Ride, ride_id)
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found")

        # Verify customer ownership
        cust_prof_res = await session.execute(select(CustomerProfile).where(CustomerProfile.user_id == customer_id))
        cust_prof = cust_prof_res.scalars().first()
        cust_prof_id = cust_prof.id if cust_prof else customer_id

        if ride.customer_id != cust_prof_id and ride.customer_id != customer_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

        if ride.status in ["IN_PROGRESS", "COMPLETED", "CANCELLED"]:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot alter stops after trip is in progress or completed")

        count_stmt = select(func.count(RideStop.id)).where(RideStop.ride_id == ride_id)
        count_res = await session.execute(count_stmt)
        stop_count = count_res.scalar() or 0
        if stop_count >= 3:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Maximum 3 intermediate stops allowed per ride")

        stop = RideStop(
            ride_id=ride_id,
            sequence_order=sequence_order,
            address=address,
            latitude=lat,
            longitude=lng
        )
        session.add(stop)

        ride.estimated_distance_km += 3.0
        ride.estimated_fare_cents += 25000
        ride.final_fare_cents += 25000

        await session.flush()
        return stop

    # ---------------- SERVER-AUTHORITATIVE WAITING TIMER ----------------
    @staticmethod
    async def start_waiting(session: AsyncSession, ride_id: str, driver_id_or_user_id: str) -> Dict[str, Any]:
        ride = await session.get(Ride, ride_id)
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found")

        driver_prof = await DispatchAdvancedService._resolve_driver_profile(session, driver_id_or_user_id)
        drv_id = driver_prof.id if driver_prof else driver_id_or_user_id

        if ride.assigned_driver_id != drv_id and ride.assigned_driver_id != driver_id_or_user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

        if ride.status != "ARRIVED":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Waiting timer can only start when driver has ARRIVED at pickup")

        now = datetime.now(timezone.utc)
        ride.waiting_started_at = now
        await session.flush()
        return {
            "ride_id": ride.id,
            "waiting_started_at": now.isoformat(),
            "status": "WAITING_ACTIVE"
        }

    @staticmethod
    async def stop_waiting(session: AsyncSession, ride_id: str, driver_id_or_user_id: str) -> Dict[str, Any]:
        ride = await session.get(Ride, ride_id)
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found")

        driver_prof = await DispatchAdvancedService._resolve_driver_profile(session, driver_id_or_user_id)
        drv_id = driver_prof.id if driver_prof else driver_id_or_user_id

        if ride.assigned_driver_id != drv_id and ride.assigned_driver_id != driver_id_or_user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

        if not ride.waiting_started_at:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Waiting timer was never started")

        now = datetime.now(timezone.utc)
        ride.waiting_ended_at = now

        started_tz = ride.waiting_started_at if ride.waiting_started_at.tzinfo else ride.waiting_started_at.replace(tzinfo=timezone.utc)
        total_seconds = (now - started_tz).total_seconds()
        total_minutes = total_seconds / 60.0

        # Waiting charges must use the exact fare version accepted at booking time.
        # Never pick an arbitrary currently active rule or fabricate a fallback rate.
        fare_rule = await session.get(FareRule, ride.fare_rule_id)
        if not fare_rule or fare_rule.category_id != ride.vehicle_category_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The booked fare-rule snapshot is unavailable; waiting charges cannot be calculated safely.",
            )
        grace_mins = fare_rule.grace_waiting_minutes
        rate_per_min = fare_rule.per_minute_waiting_cents

        billable_mins = max(0.0, total_minutes - grace_mins)
        waiting_charge = int(math.ceil(billable_mins) * rate_per_min)

        ride.billable_waiting_minutes = round(billable_mins, 2)
        ride.waiting_charge_cents = waiting_charge
        ride.final_fare_cents += waiting_charge

        await session.flush()
        return {
            "ride_id": ride.id,
            "total_waiting_minutes": round(total_minutes, 2),
            "grace_minutes": grace_mins,
            "billable_waiting_minutes": round(billable_mins, 2),
            "waiting_charge_cents": waiting_charge,
            "final_fare_cents": ride.final_fare_cents
        }

    # ---------------- AUTO-ACCEPT ----------------
    @staticmethod
    async def get_auto_accept(
        session: AsyncSession,
        driver_id_or_user_id: str
    ) -> Dict[str, Any]:
        """Return the persisted auto-accept setting without creating availability state."""
        driver_prof = await DispatchAdvancedService._resolve_driver_profile(session, driver_id_or_user_id)
        drv_id = driver_prof.id if driver_prof else driver_id_or_user_id

        stmt = select(DriverAvailability).where(DriverAvailability.driver_id == drv_id)
        res = await session.execute(stmt)
        avail = res.scalars().first()
        return {
            "driver_id": drv_id,
            "auto_accept_enabled": bool(avail.auto_accept_enabled) if avail else False,
            "auto_accept_max_distance_km": (
                avail.auto_accept_max_distance_km
                if avail and avail.auto_accept_max_distance_km is not None
                else 10.0
            ),
        }

    @staticmethod
    async def update_auto_accept(
        session: AsyncSession,
        driver_id_or_user_id: str,
        enabled: bool,
        max_distance_km: float = 5.0
    ) -> Dict[str, Any]:
        driver_prof = await DispatchAdvancedService._resolve_driver_profile(session, driver_id_or_user_id)
        drv_id = driver_prof.id if driver_prof else driver_id_or_user_id

        stmt = select(DriverAvailability).where(DriverAvailability.driver_id == drv_id)
        res = await session.execute(stmt)
        avail = res.scalars().first()
        if not avail:
            avail = DriverAvailability(
                driver_id=drv_id,
                is_online=False,
                auto_accept_enabled=enabled,
                auto_accept_max_distance_km=max_distance_km
            )
            session.add(avail)
        else:
            avail.auto_accept_enabled = enabled
            avail.auto_accept_max_distance_km = max_distance_km

        await session.flush()
        return {
            "driver_id": drv_id,
            "auto_accept_enabled": avail.auto_accept_enabled,
            "auto_accept_max_distance_km": avail.auto_accept_max_distance_km
        }

    # ---------------- DAILY TARGETS ----------------
    @staticmethod
    async def get_or_create_daily_target(
        session: AsyncSession,
        driver_id_or_user_id: str,
        target_date: Optional[str] = None
    ) -> Dict[str, Any]:
        driver_prof = await DispatchAdvancedService._resolve_driver_profile(session, driver_id_or_user_id)
        drv_id = driver_prof.id if driver_prof else driver_id_or_user_id

        date_str = target_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        stmt = select(DriverDailyTarget).where(
            DriverDailyTarget.driver_id == drv_id,
            DriverDailyTarget.target_date == date_str
        )
        res = await session.execute(stmt)
        target = res.scalars().first()
        if not target:
            target = DriverDailyTarget(
                driver_id=drv_id,
                target_date=date_str,
                target_trips=8,
                target_earnings_cents=1500000,
                bonus_incentive_cents=250000
            )
            session.add(target)
            await session.flush()

        today_start = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        today_end = today_start + timedelta(days=1)

        trips_stmt = select(
            func.count(Ride.id),
            func.coalesce(func.sum(Ride.final_fare_cents), 0)
        ).where(
            Ride.assigned_driver_id == drv_id,
            Ride.status == "COMPLETED",
            Ride.completed_at >= today_start,
            Ride.completed_at < today_end
        )
        trips_res = await session.execute(trips_stmt)
        trip_count, total_fare = trips_res.first() or (0, 0)

        achieved_earnings = int(total_fare * 0.8)
        target.is_achieved = trip_count >= target.target_trips or achieved_earnings >= target.target_earnings_cents

        await session.flush()
        return {
            "target_date": target.target_date,
            "target_trips": target.target_trips,
            "completed_trips": trip_count,
            "target_earnings_cents": target.target_earnings_cents,
            "achieved_earnings_cents": achieved_earnings,
            "bonus_cents": target.bonus_incentive_cents,
            "bonus_incentive_cents": target.bonus_incentive_cents,
            "is_achieved": target.is_achieved,
            "trips_progress_percentage": min(100.0, (trip_count / max(1, target.target_trips)) * 100),
            "earnings_progress_percentage": min(100.0, (achieved_earnings / max(1, target.target_earnings_cents)) * 100)
        }

    # ---------------- DRIVER RATINGS ----------------
    @staticmethod
    async def submit_driver_rating(
        session: AsyncSession,
        ride_id: str,
        customer_id: str,
        rating: int,
        feedback: str = ""
    ) -> Dict[str, Any]:
        if rating < 1 or rating > 5:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Rating must be between 1 and 5")

        ride = await session.get(Ride, ride_id)
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found")

        if ride.status != "COMPLETED":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only completed rides can be rated")

        if not ride.assigned_driver_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No driver was assigned to this ride")

        drv_stmt = select(DriverProfile).where(
            or_(DriverProfile.id == ride.assigned_driver_id, DriverProfile.user_id == ride.assigned_driver_id)
        )
        d_res = await session.execute(drv_stmt)
        driver_profile = d_res.scalars().first()
        if not driver_profile:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Driver profile not found")

        previous_count = int(driver_profile.rating_count or 0)
        previous_average = float(driver_profile.rating_average) if driver_profile.rating_average is not None else 0.0
        new_count = previous_count + 1
        new_avg = round(((previous_average * previous_count) + rating) / new_count, 2)
        driver_profile.rating_count = new_count
        driver_profile.rating_average = new_avg

        await session.flush()
        return {
            "ride_id": ride.id,
            "driver_id": driver_profile.id,
            "rating_submitted": rating,
            "driver_new_rating_average": driver_profile.rating_average,
            "driver_total_ratings": driver_profile.rating_count
        }

    # ---------------- HEAT MAPS (PRIVACY-CONSCIOUS) ----------------
    @staticmethod
    async def get_privacy_preserving_heatmap(session: AsyncSession, window_hours: int = 2,
                                             metric: str = "demand", minimum_count: int = 5) -> Dict[str, Any]:
        """Return rounded cells only when at least five independent records contribute."""
        from backend.domain.models import DriverLocation
        window_hours = min(72, max(1, int(window_hours)))
        minimum_count = min(100, max(5, int(minimum_count)))
        metric = metric.lower()
        if metric not in {"demand", "supply"}:
            raise HTTPException(status_code=422, detail="Metric must be demand or supply.")
        now = datetime.now(timezone.utc)
        recent_window = now - timedelta(hours=window_hours)
        if metric == "demand":
            stmt = select(func.round(Ride.pickup_latitude, 2).label("lat_bin"),
                          func.round(Ride.pickup_longitude, 2).label("lng_bin"),
                          func.count(Ride.id).label("record_count")).where(
                Ride.requested_at >= recent_window, Ride.pickup_latitude.is_not(None), Ride.pickup_longitude.is_not(None)
            ).group_by("lat_bin", "lng_bin")
            rows = (await session.execute(stmt)).all()
        else:
            latest = select(DriverLocation.driver_id, func.max(DriverLocation.recorded_at).label("latest_at")).group_by(DriverLocation.driver_id).subquery()
            stmt = select(func.round(DriverLocation.latitude, 2).label("lat_bin"),
                          func.round(DriverLocation.longitude, 2).label("lng_bin"),
                          func.count(DriverLocation.driver_id).label("record_count")).join(
                latest, (latest.c.driver_id == DriverLocation.driver_id) & (latest.c.latest_at == DriverLocation.recorded_at)
            ).join(DriverAvailability, DriverAvailability.driver_id == DriverLocation.driver_id).where(
                DriverLocation.recorded_at >= now - timedelta(minutes=5), DriverAvailability.is_online.is_(True),
                DriverAvailability.is_busy.is_(False)
            ).group_by("lat_bin", "lng_bin")
            rows = (await session.execute(stmt)).all()
        cells = []
        for lat, lng, count in rows:
            if count < minimum_count:
                continue
            cells.append({"latitude": float(lat), "longitude": float(lng), "count": int(count),
                          "intensity": round(min(1.0, max(0.1, count / max(minimum_count * 4, 1))), 2)})
        return {"clusters": cells, "metric": metric, "window_hours": window_hours,
                "minimum_group_size": minimum_count, "generated_at": now.isoformat(),
                "privacy": "Coordinates are rounded to ~1.1 km cells; cells below the minimum group size are omitted. No individual locations are returned.",
                "empty_reason": "No cells met the privacy threshold for this time window." if not cells else None}

    # ---------------- ROUTE OPTIMIZATION ----------------
    @staticmethod
    def calculate_optimized_stop_sequence(
        origin_lat: float,
        origin_lng: float,
        stops: List[Dict[str, Any]],
        destination_lat: float,
        destination_lng: float
    ) -> Dict[str, Any]:
        if not stops:
            direct_dist = DispatchAdvancedService._haversine(origin_lat, origin_lng, destination_lat, destination_lng)
            return {
                "ordered_stops": [],
                "total_distance_km": round(direct_dist, 2),
                "estimated_duration_minutes": int(direct_dist * 2.5),
                "is_optimized": True
            }

        unvisited = list(enumerate(stops))
        current_lat, current_lng = origin_lat, origin_lng
        ordered = []
        total_dist = 0.0

        while unvisited:
            best_idx = 0
            best_dist = float("inf")
            for i, (orig_order, stop) in enumerate(unvisited):
                dist = DispatchAdvancedService._haversine(current_lat, current_lng, stop["lat"], stop["lng"])
                if dist < best_dist:
                    best_dist = dist
                    best_idx = i

            orig_order, chosen_stop = unvisited.pop(best_idx)
            total_dist += best_dist
            current_lat, current_lng = chosen_stop["lat"], chosen_stop["lng"]
            ordered.append({**chosen_stop, "optimized_sequence": len(ordered) + 1})

        final_leg = DispatchAdvancedService._haversine(current_lat, current_lng, destination_lat, destination_lng)
        total_dist += final_leg

        return {
            "ordered_stops": ordered,
            "total_distance_km": round(total_dist, 2),
            "estimated_duration_minutes": int(total_dist * 2.5),
            "is_optimized": True
        }

    @staticmethod
    def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        r = 6371.0
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        delta_phi = math.radians(lat2 - lat1)
        delta_lambda = math.radians(lon2 - lon1)
        a = math.sin(delta_phi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2)**2
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return r * c

    # ---------------- DRIVER PAYOUT REQUEST ----------------
    @staticmethod
    async def request_payout(
        session: AsyncSession,
        driver_id_or_user_id: str,
        amount_cents: int,
        bank_details: Optional[Dict[str, str]] = None,
        idempotency_key: str = "",
        payout_account_id: Optional[str] = None,
    ) -> DriverPayoutRequest:
        if amount_cents < 10000:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Minimum payout request is ₹100 (10000 cents)")
        if not idempotency_key or not str(idempotency_key).strip():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Client idempotency_key is required.")
        idempotency_key = str(idempotency_key).strip()

        resolved_account_id = (payout_account_id or (bank_details or {}).get("payout_account_id") or "").strip()
        if not resolved_account_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A verified primary payout_account_id is required.",
            )

        # Lock DriverProfile row first to serialize all wallet/commission mutations for this driver,
        # even if DriverWallet does not exist yet or concurrent ride commissions arrive.
        driver_prof = (
            await session.execute(
                select(DriverProfile)
                .where(or_(DriverProfile.id == driver_id_or_user_id, DriverProfile.user_id == driver_id_or_user_id))
                .with_for_update()
            )
        ).scalars().first()
        if not driver_prof:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Driver profile not found")

        from backend.domain.models import DriverPayoutAccount
        payout_account = (
            await session.execute(
                select(DriverPayoutAccount)
                .where(DriverPayoutAccount.id == resolved_account_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if not payout_account:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payout account not found.")
        if payout_account.driver_id != driver_prof.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Payout account does not belong to this driver.")
        if payout_account.verification_status != "VERIFIED":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Payout account is not verified (status: {payout_account.verification_status}).",
            )
        if not payout_account.is_primary:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only your primary verified payout account can be used for payouts.",
            )

        # Idempotency Check: Query existing payout by unique idempotency_key
        existing_payout_stmt = select(DriverPayoutRequest).where(
            DriverPayoutRequest.idempotency_key == idempotency_key
        ).with_for_update()
        existing_payout = (await session.execute(existing_payout_stmt)).scalar_one_or_none()

        if existing_payout:
            if existing_payout.driver_id != driver_prof.id:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Idempotency key owned by another driver.")
            if existing_payout.amount_cents != amount_cents:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Idempotency key reused with different amount.")
            return existing_payout

        # Pessimistic Row Lock on Driver Wallet
        stmt = select(DriverWallet).where(DriverWallet.driver_id == driver_prof.id).with_for_update()
        d_wallet = (await session.execute(stmt)).scalar_one_or_none()
        if not d_wallet:
            d_wallet = DriverWallet(driver_id=driver_prof.id, balance_cents=0, currency="INR")
            session.add(d_wallet)
            await session.flush()

        from backend.application.services.commission_service import CommissionService
        commission_due_cents = await CommissionService.get_driver_commission_outstanding_cents(
            session,
            driver_prof.id,
        )
        current_balance_cents = int(d_wallet.balance_cents)
        withdrawable_cents = max(0, current_balance_cents - commission_due_cents)
        if amount_cents > withdrawable_cents:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Insufficient withdrawable balance after deferred commission settlement. "
                    f"Wallet: ₹{current_balance_cents / 100:.2f}; "
                    f"commission due: ₹{commission_due_cents / 100:.2f}; "
                    f"withdrawable: ₹{withdrawable_cents / 100:.2f}"
                )
            )

        # Create Payout Record inside savepoint to survive concurrent idempotency_key collision safely
        payout = DriverPayoutRequest(
            driver_id=driver_prof.id,
            amount_cents=amount_cents,
            status="REQUESTED",
            payout_account_id=payout_account.id,
            bank_account_masked=payout_account.account_number_mask,
            account_type_snapshot=payout_account.account_type,
            bank_name_snapshot=payout_account.bank_name,
            ifsc_code_snapshot=payout_account.ifsc_code,
            beneficiary_name_snapshot=payout_account.beneficiary_name,
            idempotency_key=idempotency_key
        )
        try:
            async with session.begin_nested():
                session.add(payout)
                await session.flush()
        except IntegrityError:
            existing_payout = (await session.execute(existing_payout_stmt)).scalar_one_or_none()
            if existing_payout:
                if existing_payout.driver_id != driver_prof.id:
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Idempotency key owned by another driver.")
                if existing_payout.amount_cents != amount_cents:
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Idempotency key reused with different amount.")
                return existing_payout
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Concurrent payout creation conflict.")

        # Atomic conditional SQL debit: ensures two concurrent sessions can never double-spend the same balance.
        now = datetime.now(timezone.utc)
        total_debit_cents = commission_due_cents + amount_cents
        debit_result = await session.execute(
            update(DriverWallet)
            .where(
                DriverWallet.driver_id == driver_prof.id,
                DriverWallet.balance_cents >= total_debit_cents,
            )
            .values(
                balance_cents=DriverWallet.balance_cents - total_debit_cents,
                updated_at=now,
            )
            .returning(DriverWallet.balance_cents)
        )
        new_balance_cents = debit_result.scalar_one_or_none()
        if new_balance_cents is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Insufficient withdrawable balance after concurrent wallet update.",
            )
        await session.refresh(d_wallet)

        # Settle outstanding commission first, then place the payout hold atomically in the ledger.
        balance_after_commission = new_balance_cents + amount_cents
        if commission_due_cents > 0:
            session.add(DriverCommissionSettlement(
                driver_id=driver_prof.id,
                payout_request_id=payout.id,
                amount_cents=commission_due_cents,
                currency=d_wallet.currency or "INR",
                created_at=now,
            ))
            session.add(DriverLedgerEntry(
                id=str(uuid.uuid4()),
                driver_id=driver_prof.id,
                entry_type="DEBIT",
                category="COMMISSION_SETTLEMENT",
                amount_cents=-commission_due_cents,
                balance_after_cents=balance_after_commission,
                reference_id=payout.id,
                description=f"Deferred platform commission settled at payout request ({payout.id[:8]})",
                created_at=now,
            ))

        hold_entry = DriverLedgerEntry(
            id=str(uuid.uuid4()),
            driver_id=driver_prof.id,
            entry_type="DEBIT",
            category="PAYOUT_HOLD",
            amount_cents=amount_cents,
            balance_after_cents=new_balance_cents,
            reference_id=payout.id,
            description=f"Driver payout request placed under review ({payout.id[:8]})",
            created_at=now
        )
        session.add(hold_entry)
        await session.flush()
        return payout