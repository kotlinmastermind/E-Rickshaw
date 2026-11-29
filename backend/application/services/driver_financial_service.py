"""
Chauffeur Financials, Shift Tracking, Incentives, Payouts & Welfare Service
Part 11 (Features 251 to 275)
"""
import io
import csv
import uuid
import secrets
import math
import json
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import Optional, List, Dict, Any
from sqlalchemy import select, and_, or_, desc, func
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException, status

from backend.domain.models import (
    User, DriverProfile, Ride, Vehicle, RideToll,
    DriverShift, DriverWeeklyGoal, DriverPayoutAccount, DriverPayoutSchedule,
    DriverLedgerEntry, DriverIncentiveProgress, DriverOperatingExpense,
    DriverFinancialSupportRequest, DriverPayoutReconciliation,
    DriverPayoutRequest, CommissionRule, AdministrativeAuditLog,
    Wallet, WalletTransaction, DriverWallet, RideAssignment, DriverRating, IncidentReport
)

# Standard Luxury Service Zones for Comparative Earnings (Feature 274)
LUXURY_SERVICE_ZONES = [
    {
        "zone_code": "ZONE_AIRPORT_VIP",
        "zone_name": "International Airport VIP Terminal Corridor",
        "avg_hourly_earnings_rupees": 850,
        "trip_velocity_per_hour": 1.4,
        "avg_tip_rupees": 180,
        "demand_index": "VERY_HIGH",
        "surge_frequency": "65% of operating hours"
    },
    {
        "zone_code": "ZONE_BKC_FINANCIAL",
        "zone_name": "Bandra Kurla Financial Enclave (BKC)",
        "avg_hourly_earnings_rupees": 780,
        "trip_velocity_per_hour": 1.8,
        "avg_tip_rupees": 140,
        "demand_index": "HIGH",
        "surge_frequency": "45% of operating hours"
    },
    {
        "zone_code": "ZONE_SOUTH_MUMBAI",
        "zone_name": "South Mumbai Heritage & Diplomatic Enclave",
        "avg_hourly_earnings_rupees": 720,
        "trip_velocity_per_hour": 1.2,
        "avg_tip_rupees": 220,
        "demand_index": "HIGH",
        "surge_frequency": "50% of operating hours"
    },
    {
        "zone_code": "ZONE_SUBURBAN_LUXURY",
        "zone_name": "Suburban Luxury Coastal Corridor (Juhu / Bandra)",
        "avg_hourly_earnings_rupees": 650,
        "trip_velocity_per_hour": 1.5,
        "avg_tip_rupees": 120,
        "demand_index": "MODERATE",
        "surge_frequency": "30% of operating hours"
    }
]

# 7-Day Demand Forecast Schedule (Feature 273)
DEMAND_FORECAST_DAYS = [
    {"day": "Monday", "peak_window": "06:30 - 11:00", "expected_surge": 1.6, "primary_zone": "Airport VIP & BKC Financial", "recommended_shift": "MORNING_EXECUTIVE"},
    {"day": "Tuesday", "peak_window": "07:00 - 10:30", "expected_surge": 1.4, "primary_zone": "BKC Financial Corridor", "recommended_shift": "MORNING_EXECUTIVE"},
    {"day": "Wednesday", "peak_window": "17:00 - 21:30", "expected_surge": 1.5, "primary_zone": "Diplomatic Enclave & BKC", "recommended_shift": "EVENING_EMBASSY"},
    {"day": "Thursday", "peak_window": "18:00 - 22:30", "expected_surge": 1.7, "primary_zone": "Luxury Dining & Airport T3", "recommended_shift": "EVENING_EXECUTIVE"},
    {"day": "Friday", "peak_window": "18:30 - 02:00", "expected_surge": 2.2, "primary_zone": "South Mumbai & Luxury Hotels", "recommended_shift": "NIGHT_GALA"},
    {"day": "Saturday", "peak_window": "12:00 - 23:00", "expected_surge": 1.9, "primary_zone": "Private Aviation & Valet Clubs", "recommended_shift": "FULL_DAY_VIP"},
    {"day": "Sunday", "peak_window": "16:00 - 23:30", "expected_surge": 1.8, "primary_zone": "Airport Return Corridors", "recommended_shift": "EVENING_AIRPORT"}
]


class DriverFinancialService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _get_driver_profile(self, user_id_or_driver_id: str) -> DriverProfile:
        # Check by user_id
        stmt = select(DriverProfile).where(DriverProfile.user_id == user_id_or_driver_id)
        res = await self.db.execute(stmt)
        driver = res.scalars().first()
        if not driver:
            # Check by driver_id directly
            stmt2 = select(DriverProfile).where(DriverProfile.id == user_id_or_driver_id)
            res2 = await self.db.execute(stmt2)
            driver = res2.scalars().first()
        if not driver:
            user = await self.db.get(User, user_id_or_driver_id)
            if user:
                # Use the canonical profile initializer; it creates a zero-balance wallet
                # and never seeds sample ratings, trips, or money.
                from backend.application.services.driver_service import DriverService
                driver = await DriverService(self.db).get_or_create_profile(user.id)
            else:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Driver profile not found.")
        return driver

    # -------------------------------------------------------------------------
    # Feature 251: Earnings dashboard by day and week
    # Feature 253: Net earnings after commission
    # -------------------------------------------------------------------------
    async def get_earnings_dashboard(self, user_id_or_driver_id: str, days: int = 14) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        india_now = datetime.now(ZoneInfo("Asia/Kolkata"))
        today_start_local = india_now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_start = today_start_local.astimezone(timezone.utc)

        # Query all completed rides
        stmt = (
            select(Ride)
            .where(Ride.assigned_driver_id == driver.id, Ride.status == "COMPLETED")
            .order_by(Ride.completed_at.desc())
        )
        res = await self.db.execute(stmt)
        rides = res.scalars().all()

        from backend.domain.models.extended_models import RideCommissionSnapshot

        ride_ids = [r.id for r in rides]
        snapshots_by_ride: dict[str, RideCommissionSnapshot] = {}
        if ride_ids:
            snap_res = await self.db.execute(
                select(RideCommissionSnapshot).where(RideCommissionSnapshot.ride_id.in_(ride_ids))
            )
            snapshots_by_ride = {s.ride_id: s for s in snap_res.scalars().all()}

        ride_comm_map: dict[str, int] = {}
        ride_pct_map: dict[str, float] = {}
        missing_snapshot_count = 0
        for r in rides:
            snap_row = snapshots_by_ride.get(r.id)
            if snap_row is not None:
                ride_comm_map[r.id] = snap_row.commission_cents
                ride_pct_map[r.id] = snap_row.commission_percentage
            else:
                missing_snapshot_count += 1
                ride_comm_map[r.id] = 0

        total_gross_cents = sum(r.final_fare_cents or 0 for r in rides)
        total_commission_cents = sum(ride_comm_map.get(r.id, 0) for r in rides)
        total_tips_cents = sum(getattr(r, "tip_cents", 0) or 0 for r in rides)
        total_net_cents = total_gross_cents + total_tips_cents

        # Calculate today's figures using India Standard Time (the product's operating timezone).
        today_rides = [
            r for r in rides
            if r.completed_at and (r.completed_at if r.completed_at.tzinfo else r.completed_at.replace(tzinfo=timezone.utc)) >= today_start
        ]
        today_gross_cents = sum(r.final_fare_cents or 0 for r in today_rides)
        today_commission_cents = sum(ride_comm_map.get(r.id, 0) for r in today_rides)
        today_tips_cents = sum(getattr(r, "tip_cents", 0) or 0 for r in today_rides)
        today_net_cents = today_gross_cents + today_tips_cents
        today_effective_pct = (
            round((today_commission_cents / today_gross_cents) * 100.0, 2)
            if today_gross_cents > 0
            else 0.0
        )

        # Calculate this week's figures (Monday to Sunday) in India Standard Time.
        monday_start_local = today_start_local - timedelta(days=india_now.weekday())
        monday_start = monday_start_local.astimezone(timezone.utc)
        next_monday_start = monday_start + timedelta(days=7)
        week_rides = [
            r for r in rides
            if r.completed_at
            and monday_start <= (r.completed_at if r.completed_at.tzinfo else r.completed_at.replace(tzinfo=timezone.utc)) < next_monday_start
        ]
        week_gross_cents = sum(r.final_fare_cents or 0 for r in week_rides)
        week_commission_cents = sum(ride_comm_map.get(r.id, 0) for r in week_rides)
        week_tips_cents = sum(getattr(r, "tip_cents", 0) or 0 for r in week_rides)
        # Commission is deferred and reported separately; never subtract it from gross driver earnings.
        week_net_cents = week_gross_cents + week_tips_cents

        # Daily breakdown (past `days` days)
        daily_breakdown = []
        for i in range(days):
            day_local = today_start_local - timedelta(days=i)
            next_day_local = day_local + timedelta(days=1)
            day_dt = day_local.astimezone(timezone.utc)
            next_day_dt = next_day_local.astimezone(timezone.utc)
            matching = [
                r for r in rides
                if r.completed_at and day_dt <= (r.completed_at if r.completed_at.tzinfo else r.completed_at.replace(tzinfo=timezone.utc)) < next_day_dt
            ]
            d_gross = sum(r.final_fare_cents or 0 for r in matching)
            d_comm = sum(ride_comm_map.get(r.id, 0) for r in matching)
            d_tips = sum(getattr(r, "tip_cents", 0) or 0 for r in matching)
            d_net = d_gross + d_tips
            daily_breakdown.append({
                "date": day_local.strftime("%Y-%m-%d"),
                "day_name": day_local.strftime("%a"),
                "trips_count": len(matching),
                "gross_fare_cents": d_gross,
                "gross_fare_rupees": round(d_gross / 100, 2),
                "commission_cents": d_comm,
                "tips_cents": d_tips,
                "gross_earnings_cents": d_gross,
                "gross_earnings_rupees": round(d_gross / 100, 2),
                "net_earnings_cents": d_net,
                "net_earnings_rupees": round(d_net / 100, 2),
                "online_hours": round(min(10.0, len(matching) * 0.9), 1)
            })

        # Weekly breakdown (last 4 weeks)
        weekly_breakdown = []
        for w in range(4):
            w_start_local = monday_start_local - timedelta(weeks=w)
            w_end_local = w_start_local + timedelta(days=7)
            w_start = w_start_local.astimezone(timezone.utc)
            w_end = w_end_local.astimezone(timezone.utc)
            w_matching = [
                r for r in rides
                if r.completed_at and w_start <= (r.completed_at if r.completed_at.tzinfo else r.completed_at.replace(tzinfo=timezone.utc)) < w_end
            ]
            wg = sum(r.final_fare_cents or 0 for r in w_matching)
            wc = sum(ride_comm_map.get(r.id, 0) for r in w_matching)
            wt = sum(getattr(r, "tip_cents", 0) or 0 for r in w_matching)
            wn = wg + wt
            weekly_breakdown.append({
                "week_label": f"Week of {w_start_local.strftime('%b %d')}",
                "week_start": w_start_local.strftime("%Y-%m-%d"),
                "trips_count": len(w_matching),
                "gross_earnings_cents": wg,
                "gross_earnings_rupees": round(wg / 100, 2),
                "commission_accrued_cents": wc,
                "gross_earnings_including_tips_cents": wg + wt,
                "net_earnings_cents": wn,
                "net_earnings_rupees": round(wn / 100, 2),
                "commission_cents": wc,
                "tips_cents": wt
            })

        stmt_w = select(DriverWallet).where(DriverWallet.driver_id == driver.id)
        d_wallet = (await self.db.execute(stmt_w)).scalar_one_or_none()
        current_balance = d_wallet.balance_cents if d_wallet else driver.wallet_balance_cents
        currency_code = d_wallet.currency if d_wallet else "INR"

        from backend.application.services.commission_service import CommissionService
        commission_outstanding_cents = await CommissionService.get_driver_commission_outstanding_cents(
            self.db,
            driver.id,
        )
        withdrawable_balance_cents = max(0, int(current_balance) - commission_outstanding_cents)

        return {
            "driver_id": driver.id,
            "currency": currency_code,
            "gross_earnings_cents": total_gross_cents,
            "gross_earnings_rupees": round(total_gross_cents / 100, 2),
            "commission_accrued_cents": total_commission_cents,
            "commission_snapshot_missing_count": missing_snapshot_count,
            "wallet_balance_cents": current_balance,
            "wallet_balance_rupees": round(current_balance / 100, 2),
            "commission_outstanding_cents": commission_outstanding_cents,
            "withdrawable_balance_cents": withdrawable_balance_cents,
            "withdrawable_balance_rupees": round(withdrawable_balance_cents / 100, 2),
            "today": {
                "trips_count": len(today_rides),
                "gross_earnings_cents": today_gross_cents,
                "gross_earnings_rupees": round(today_gross_cents / 100, 2),
                "gross_fare_cents": today_gross_cents,
                "commission_cents": today_commission_cents,
                "tips_cents": today_tips_cents,
                "net_earnings_cents": today_net_cents,
                "net_earnings_rupees": round(today_net_cents / 100, 2),
                "commission_rate_percentage": today_effective_pct
            },
            "this_week": {
                "trips_count": len(week_rides),
                "gross_fare_cents": week_gross_cents,
                "gross_earnings_cents": week_gross_cents,
                "gross_earnings_rupees": round(week_gross_cents / 100, 2),
                "commission_cents": week_commission_cents,
                "commission_accrued_cents": week_commission_cents,
                "tips_cents": week_tips_cents,
                "gross_earnings_including_tips_cents": week_gross_cents + week_tips_cents,
                "net_earnings_cents": week_net_cents,
                "net_earnings_rupees": round(week_net_cents / 100, 2)
            },
            "all_time": {
                "total_trips": len(rides),
                "total_gross_cents": total_gross_cents,
                "total_gross_rupees": round(total_gross_cents / 100, 2),
                "total_commission_cents": total_commission_cents,
                "total_net_cents": total_net_cents,
                "total_net_rupees": round(total_net_cents / 100, 2)
            },
            "daily_history": daily_breakdown,
            "weekly_history": weekly_breakdown,
            "commission_snapshot_missing_count": missing_snapshot_count
        }

    # -------------------------------------------------------------------------
    # Feature 252: Earnings breakdown by ride
    # -------------------------------------------------------------------------
    async def get_ride_earnings_breakdown(self, user_id_or_driver_id: str, ride_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        ride = await self.db.get(Ride, ride_id)
        if not ride or ride.assigned_driver_id != driver.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found or access denied.")

        fare_cents = ride.final_fare_cents
        if fare_cents is None:
            fare_cents = ride.estimated_fare_cents
        if fare_cents is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ride fare has not been finalized or estimated."
            )

        from backend.domain.models.extended_models import RideCommissionSnapshot
        snapshot = (
            await self.db.execute(
                select(RideCommissionSnapshot).where(RideCommissionSnapshot.ride_id == ride.id)
            )
        ).scalar_one_or_none()

        commission_cents = int(snapshot.commission_cents) if snapshot else None
        commission_percentage = float(snapshot.commission_percentage) if snapshot else None
        tip_cents = int(getattr(ride, "tip_cents", 0) or 0)
        toll_cents = int(getattr(ride, "toll_cents", 0) or 0)
        driver_gross_cents = int(fare_cents) + tip_cents + toll_cents

        return {
            "ride_id": ride.id,
            "status": ride.status,
            "pickup_address": ride.pickup_address,
            "destination_address": ride.destination_address,
            "completed_at": ride.completed_at.isoformat() if ride.completed_at else None,
            "distance_km": ride.actual_distance_km if ride.actual_distance_km is not None else ride.estimated_distance_km,
            "duration_minutes": ride.actual_duration_minutes if ride.actual_duration_minutes is not None else ride.estimated_duration_minutes,
            "fare_breakdown": {
                "components_available": False,
                "base_fare_cents": None,
                "distance_fare_cents": None,
                "time_fare_cents": None,
                "amenities_concierge_cents": None,
                "gross_fare_cents": int(fare_cents),
                "gross_fare_rupees": round(int(fare_cents) / 100, 2)
            },
            "deductions_and_supplements": {
                "platform_commission_cents": commission_cents,
                "platform_commission_percentage": commission_percentage,
                "commission_classification": snapshot.commission_classification if snapshot else None,
                "commission_snapshot_available": snapshot is not None,
                "customer_tip_cents": tip_cents,
                "customer_tip_rupees": round(tip_cents / 100, 2),
                "toll_reimbursement_cents": toll_cents,
                "toll_reimbursement_rupees": round(toll_cents / 100, 2)
            },
            "driver_gross_earnings_cents": driver_gross_cents,
            "driver_gross_earnings_rupees": round(driver_gross_cents / 100, 2),
            "net_driver_earnings_cents": driver_gross_cents,
            "net_driver_earnings_rupees": round(driver_gross_cents / 100, 2),
            "settlement_status": "COMMISSION_TRACKED_DEFERRED" if snapshot else "COMMISSION_SNAPSHOT_UNAVAILABLE"
        }

    # -------------------------------------------------------------------------
    # Toll Entry & Expense Integration
    # -------------------------------------------------------------------------
    async def record_ride_toll(
        self,
        user_id_or_driver_id: str,
        ride_id: str,
        toll_amount_rupees: float,
        toll_name: str,
        latitude: Optional[float] = None,
        longitude: Optional[float] = None,
        receipt_url: Optional[str] = None
    ) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        ride = await self.db.get(Ride, ride_id)
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")

        if ride.assigned_driver_id != driver.id and getattr(ride, "driver_id", None) != driver.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not the assigned chauffeur for this ride.")

        valid_statuses = ("ACCEPTED", "ARRIVED", "IN_PROGRESS", "COMPLETED")
        if ride.status not in valid_statuses:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Toll cannot be added to ride with status {ride.status}.")

        if toll_amount_rupees <= 0 or toll_amount_rupees > 5000:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Toll amount must be between ₹1.00 and ₹5,000.00.")

        clean_toll_name = (toll_name or "Highway / Municipal Toll").strip()
        amount_cents = int(round(toll_amount_rupees * 100))

        # Check duplicate submission within 5 minutes
        five_mins_ago = datetime.now(timezone.utc) - timedelta(minutes=5)
        dup_stmt = select(RideToll).where(
            RideToll.ride_id == ride.id,
            RideToll.amount_cents == amount_cents,
            RideToll.toll_name == clean_toll_name,
            RideToll.created_at >= five_mins_ago
        )
        existing_dup = (await self.db.execute(dup_stmt)).scalars().first()
        if existing_dup:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A toll with this identical amount and plaza name was recently submitted.")

        # Insert RideToll record
        toll = RideToll(
            ride_id=ride.id,
            driver_id=driver.id,
            amount_cents=amount_cents,
            toll_name=clean_toll_name,
            latitude=latitude,
            longitude=longitude,
            status="APPROVED",
            receipt_url=receipt_url
        )
        self.db.add(toll)

        # Update Ride total tolls and final fare
        ride.toll_cents = (getattr(ride, "toll_cents", 0) or 0) + amount_cents
        current_fare = ride.final_fare_cents or ride.estimated_fare_cents or 0
        ride.final_fare_cents = current_fare + amount_cents
        ride.fare_difference_cents = (ride.fare_difference_cents or 0) + amount_cents
        ride.fare_change_reason = f"Toll surcharge added: {clean_toll_name} (₹{toll_amount_rupees:.2f})"

        # Add Ledger entry for driver reimbursement
        ledger_entry = DriverLedgerEntry(
            driver_id=driver.id,
            entry_type="CREDIT",
            category="TOLL_REIMBURSEMENT",
            amount_cents=amount_cents,
            reference_id=ride.id,
            description=f"Toll reimbursement: {clean_toll_name} for Ride #{ride.id[:8]}",
            balance_after_cents=amount_cents
        )
        self.db.add(ledger_entry)

        await self.db.commit()
        await self.db.refresh(toll)

        return {
            "toll_id": toll.id,
            "ride_id": ride.id,
            "toll_name": toll.toll_name,
            "amount_cents": toll.amount_cents,
            "amount_rupees": round(toll.amount_cents / 100, 2),
            "status": toll.status,
            "total_ride_toll_cents": ride.toll_cents,
            "total_ride_fare_cents": ride.final_fare_cents,
            "total_ride_fare_rupees": round(ride.final_fare_cents / 100, 2),
            "created_at": toll.created_at.isoformat()
        }

    async def get_ride_tolls(self, user_id_or_driver_id: str, ride_id: str) -> List[Dict[str, Any]]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        ride = await self.db.get(Ride, ride_id)
        if not ride:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ride not found.")

        tolls_stmt = select(RideToll).where(RideToll.ride_id == ride.id).order_by(RideToll.created_at.asc())
        tolls = (await self.db.execute(tolls_stmt)).scalars().all()

        return [
            {
                "toll_id": t.id,
                "ride_id": t.ride_id,
                "toll_name": t.toll_name,
                "amount_cents": t.amount_cents,
                "amount_rupees": round(t.amount_cents / 100, 2),
                "status": t.status,
                "latitude": t.latitude,
                "longitude": t.longitude,
                "created_at": t.created_at.isoformat()
            }
            for t in tolls
        ]

    # -------------------------------------------------------------------------
    # Feature 256: Driver shift start and end tracking
    # Feature 254: Earnings forecast for current shift
    # Feature 271: Work-hour reminders
    # Feature 272: Break reminders
    # -------------------------------------------------------------------------
    async def start_shift(self, user_id_or_driver_id: str, vehicle_id: Optional[str] = None, start_odometer_km: Optional[float] = None) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        now = datetime.now(timezone.utc)

        # Check if already has active shift
        stmt = select(DriverShift).where(DriverShift.driver_id == driver.id, DriverShift.status.in_(["ACTIVE", "PAUSED_BREAK"]))
        res = await self.db.execute(stmt)
        active_shift = res.scalars().first()
        if active_shift:
            return {
                "shift_id": active_shift.id,
                "status": active_shift.status,
                "started_at": active_shift.started_at.isoformat(),
                "message": "Shift is already active."
            }

        shift = DriverShift(
            driver_id=driver.id,
            vehicle_id=vehicle_id,
            started_at=now,
            status="ACTIVE",
            start_odometer_km=start_odometer_km,
            shift_forecast_cents=0
        )
        self.db.add(shift)
        await self.db.commit()
        await self.db.refresh(shift)

        return {
            "shift_id": shift.id,
            "driver_id": driver.id,
            "status": "ACTIVE",
            "started_at": shift.started_at.isoformat(),
            "start_odometer_km": shift.start_odometer_km,
            "message": "Driver shift started."
        }

    async def end_shift(self, user_id_or_driver_id: str, end_odometer_km: Optional[float] = None) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        now = datetime.now(timezone.utc)

        stmt = select(DriverShift).where(DriverShift.driver_id == driver.id, DriverShift.status.in_(["ACTIVE", "PAUSED_BREAK"]))
        res = await self.db.execute(stmt)
        shift = res.scalars().first()
        if not shift:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No active shift to clock out.")

        start_dt = shift.started_at if shift.started_at.tzinfo else shift.started_at.replace(tzinfo=timezone.utc)
        duration_minutes = int((now - start_dt).total_seconds() / 60)
        if end_odometer_km is not None and shift.start_odometer_km is not None and end_odometer_km < shift.start_odometer_km:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Closing odometer cannot be less than the opening odometer.")
        shift.ended_at = now
        shift.status = "COMPLETED"
        shift.end_odometer_km = end_odometer_km
        shift.online_minutes = duration_minutes

        await self.db.commit()
        await self.db.refresh(shift)

        return {
            "shift_id": shift.id,
            "status": "COMPLETED",
            "started_at": shift.started_at.isoformat(),
            "ended_at": shift.ended_at.isoformat(),
            "total_online_minutes": shift.online_minutes,
            "total_online_hours": round(shift.online_minutes / 60.0, 2),
            "trips_completed": shift.trips_completed,
            "shift_gross_earnings_rupees": round(shift.shift_gross_earnings_cents / 100, 2),
            "shift_net_earnings_rupees": round(shift.shift_net_earnings_cents / 100, 2),
            "distance_km": round(shift.end_odometer_km - shift.start_odometer_km, 1) if shift.end_odometer_km is not None and shift.start_odometer_km is not None else None,
            "message": "Driver shift closed successfully."
        }

    async def get_current_shift_status(self, user_id_or_driver_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        now = datetime.now(timezone.utc)

        stmt = (
            select(DriverShift)
            .where(
                DriverShift.driver_id == driver.id,
                DriverShift.status.in_(["ACTIVE", "PAUSED_BREAK"])
            )
            .order_by(DriverShift.started_at.desc())
            .limit(1)
        )
        res = await self.db.execute(stmt)
        shift = res.scalars().first()

        if not shift:
            last_shift_stmt = (
                select(DriverShift)
                .where(DriverShift.driver_id == driver.id)
                .order_by(DriverShift.created_at.desc())
                .limit(1)
            )
            last_res = await self.db.execute(last_shift_stmt)
            last_shift = last_res.scalars().first()
            last_odo = None
            if last_shift is not None:
                last_odo = last_shift.end_odometer_km
            return {
                "has_active_shift": False,
                "active_shift": None,
                "shift_id": None,
                "status": "OFF_DUTY",
                "started_at": None,
                "shift_start_time": None,
                "start_odometer_km": None,
                "last_closing_odometer_km": float(last_odo) if last_odo is not None else None,
                "elapsed_minutes": None,
                "elapsed_hours": None,
                "continuous_driving_minutes": None,
                "trips_completed": None,
                "current_net_earnings_cents": None,
                "current_net_earnings_rupees": None,
                "forecast": None,
                "compliance_reminders": None,
            }

        start_dt = (
            shift.started_at
            if shift.started_at.tzinfo
            else shift.started_at.replace(tzinfo=timezone.utc)
        )
        elapsed_mins = max(0, int((now - start_dt).total_seconds() / 60))
        continuous_mins = max(0, elapsed_mins - (shift.break_minutes or 0))

        # Forecast only from earnings actually recorded for this shift. Do not
        # fabricate an hourly pace or a high-confidence projection before a ride
        # has contributed real earnings.
        forecast = None
        if shift.shift_net_earnings_cents > 0:
            elapsed_hours = elapsed_mins / 60.0
            remaining_hours = max(0.0, 8.0 - elapsed_hours)
            hourly_pace = shift.shift_net_earnings_cents / max(1.0, elapsed_hours)
            forecast_cents = int(
                shift.shift_net_earnings_cents + (hourly_pace * remaining_hours)
            )
            forecast = {
                "projected_shift_total_cents": forecast_cents,
                "projected_shift_total_rupees": round(forecast_cents / 100, 2),
                "remaining_hours": round(remaining_hours, 1),
                "confidence_level": "ESTIMATE",
                "notes": "Projection uses only earnings recorded in this shift so far.",
            }

        needs_break = continuous_mins >= 240
        over_limit = elapsed_mins >= 600
        compliance_reminders = {
            "continuous_driving_warning": needs_break,
            "max_shift_limit_reached": over_limit,
            "break_recommended": needs_break or (
                continuous_mins >= 120 and (shift.break_minutes or 0) == 0
            ),
            "advisory_message": (
                "Mandatory 10-hour daily drive cap reached. Please conclude shift."
                if over_limit
                else "You have driven continuously for over 4 hours. A 15-minute wellness break is required."
                if needs_break
                else "Shift pacing is within the configured limits."
            ),
        }
        current_net_cents = shift.shift_net_earnings_cents or 0
        active_shift = {
            "shift_id": shift.id,
            "status": shift.status,
            "started_at": shift.started_at.isoformat(),
            "start_odometer_km": (
                float(shift.start_odometer_km)
                if shift.start_odometer_km is not None
                else None
            ),
            "elapsed_minutes": elapsed_mins,
            "elapsed_hours": round(elapsed_mins / 60.0, 2),
            "continuous_driving_minutes": continuous_mins,
            "trips_completed": shift.trips_completed,
            "current_net_earnings_cents": current_net_cents,
            "current_net_earnings_rupees": round(current_net_cents / 100, 2),
        }
        return {
            "has_active_shift": True,
            "active_shift": active_shift,
            **active_shift,
            "shift_start_time": shift.started_at.isoformat(),
            "last_closing_odometer_km": None,
            "forecast": forecast,
            "compliance_reminders": compliance_reminders,
        }

    async def record_shift_break(self, user_id_or_driver_id: str, duration_minutes: int = 15) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        now = datetime.now(timezone.utc)

        stmt = select(DriverShift).where(DriverShift.driver_id == driver.id, DriverShift.status.in_(["ACTIVE", "PAUSED_BREAK"]))
        res = await self.db.execute(stmt)
        shift = res.scalars().first()
        if not shift:
            raise HTTPException(status_code=400, detail="No active shift found.")

        shift.break_minutes += duration_minutes
        shift.continuous_driving_minutes = 0  # reset continuous drive clock
        shift.last_break_prompt_at = now
        await self.db.commit()

        return {
            "shift_id": shift.id,
            "total_break_minutes": shift.break_minutes,
            "continuous_driving_minutes_reset": 0,
            "message": f"Wellness break of {duration_minutes} minutes logged. Continuous driving clock reset."
        }

    # -------------------------------------------------------------------------
    # Feature 255: Online time and utilization report
    # -------------------------------------------------------------------------
    async def get_utilization_report(self, user_id_or_driver_id: str, days: int = 7) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        now = datetime.now(timezone.utc)
        since_dt = now - timedelta(days=days)

        stmt = select(DriverShift).where(DriverShift.driver_id == driver.id, DriverShift.started_at >= since_dt)
        res = await self.db.execute(stmt)
        shifts = res.scalars().all()

        total_online_mins = sum(s.online_minutes for s in shifts)
        total_on_trip_mins = sum(s.on_trip_minutes for s in shifts)
        total_idle_mins = max(0, total_online_mins - total_on_trip_mins)
        utilization_pct = round((total_on_trip_mins / total_online_mins) * 100, 1) if total_online_mins > 0 else 0.0

        offered_count = (await self.db.execute(
            select(func.count(RideAssignment.id)).where(
                RideAssignment.driver_id == driver.id,
                RideAssignment.created_at >= since_dt,
            )
        )).scalar_one() or 0
        accepted_count = (await self.db.execute(
            select(func.count(RideAssignment.id)).where(
                RideAssignment.driver_id == driver.id,
                RideAssignment.created_at >= since_dt,
                RideAssignment.status.in_(["ACCEPTED", "COMPLETED"]),
            )
        )).scalar_one() or 0
        assigned_rides = (await self.db.execute(
            select(func.count(Ride.id)).where(
                Ride.assigned_driver_id == driver.id,
                Ride.requested_at >= since_dt,
            )
        )).scalar_one() or 0
        completed_rides = (await self.db.execute(
            select(func.count(Ride.id)).where(
                Ride.assigned_driver_id == driver.id,
                Ride.requested_at >= since_dt,
                Ride.status == "COMPLETED",
            )
        )).scalar_one() or 0
        acceptance_rate = round((accepted_count / offered_count) * 100, 1) if offered_count > 0 else 0.0
        completion_rate = round((completed_rides / assigned_rides) * 100, 1) if assigned_rides > 0 else 0.0

        return {
            "period_days": days,
            "total_shifts_count": len(shifts),
            "total_online_hours": round(total_online_mins / 60.0, 1),
            "on_trip_hours": round(total_on_trip_mins / 60.0, 1),
            "idle_waiting_hours": round(total_idle_mins / 60.0, 1),
            "utilization_percentage": utilization_pct,
            "acceptance_rate_percentage": acceptance_rate,
            "completion_rate_percentage": completion_rate,
            "avg_wait_between_trips_minutes": round(total_idle_mins / completed_rides, 1) if completed_rides > 0 else 0.0,
            "efficiency_grade": "MASTER_CHAUFFEUR_OPTIMAL" if utilization_pct >= 65.0 else "STANDARD"
        }

    # -------------------------------------------------------------------------
    # Feature 257: Weekly earnings goal
    # -------------------------------------------------------------------------
    async def get_weekly_goal(self, user_id_or_driver_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        now = datetime.now(timezone.utc)
        monday_str = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")

        stmt = select(DriverWeeklyGoal).where(DriverWeeklyGoal.driver_id == driver.id, DriverWeeklyGoal.week_start_date == monday_str)
        res = await self.db.execute(stmt)
        goal = res.scalars().first()

        if not goal:
            # Query actual completed rides for this driver for the current week
            week_start_dt = datetime.strptime(monday_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            rides_stmt = select(
                func.coalesce(func.sum(Ride.final_fare_cents), 0),
                func.count(Ride.id)
            ).where(
                Ride.assigned_driver_id == driver.id,
                Ride.status == "COMPLETED",
                Ride.completed_at >= week_start_dt
            )
            rides_res = await self.db.execute(rides_stmt)
            row = rides_res.first()
            actual_cents = int(row[0]) if row and row[0] is not None else 0
            actual_trips = int(row[1]) if row and row[1] is not None else 0

            goal = DriverWeeklyGoal(
                driver_id=driver.id,
                week_start_date=monday_str,
                target_earnings_cents=0,  # 0 until explicitly set by driver
                current_earnings_cents=actual_cents,
                target_trips=None,
                current_trips=actual_trips,
                is_achieved=False
            )
            self.db.add(goal)
            await self.db.commit()
            await self.db.refresh(goal)

        pct = min(100.0, round((goal.current_earnings_cents / max(1, goal.target_earnings_cents)) * 100.0, 1)) if goal.target_earnings_cents > 0 else 0.0
        remaining_cents = max(0, goal.target_earnings_cents - goal.current_earnings_cents)
        days_left = max(1, 7 - now.weekday())

        return {
            "id": goal.id,
            "week_start_date": goal.week_start_date,
            "target_earnings_rupees": round(goal.target_earnings_cents / 100, 2),
            "target_net_rupees": round(goal.target_earnings_cents / 100, 2),
            "target_net_cents": goal.target_earnings_cents,
            "current_earnings_rupees": round(goal.current_earnings_cents / 100, 2),
            "current_net_rupees": round(goal.current_earnings_cents / 100, 2),
            "current_net_cents": goal.current_earnings_cents,
            "remaining_rupees": round(remaining_cents / 100, 2),
            "progress_percentage": pct,
            "target_trips": goal.target_trips,
            "current_trips": goal.current_trips,
            "is_achieved": goal.is_achieved,
            "days_left_in_week": days_left,
            "days_remaining": days_left,
            "daily_target_needed_rupees": round((remaining_cents / 100) / days_left, 2) if days_left > 0 and goal.target_earnings_cents > 0 else 0.0,
            "pace_status": "AHEAD_OF_PACE" if pct >= ((now.weekday() + 1) / 7.0 * 100) and goal.target_earnings_cents > 0 else ("ON_PACE" if goal.target_earnings_cents > 0 else "NO_GOAL"),
            "pace_message": "Pacing steadily towards your goal." if goal.target_earnings_cents > 0 else "Set a weekly goal to begin pace tracking."
        }

    async def update_weekly_goal(self, user_id_or_driver_id: str, target_earnings_rupees: float, target_trips: Optional[int] = None) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        now = datetime.now(timezone.utc)
        monday_str = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")

        stmt = select(DriverWeeklyGoal).where(DriverWeeklyGoal.driver_id == driver.id, DriverWeeklyGoal.week_start_date == monday_str)
        res = await self.db.execute(stmt)
        goal = res.scalars().first()

        target_cents = int(target_earnings_rupees * 100)
        if not goal:
            goal = DriverWeeklyGoal(
                driver_id=driver.id,
                week_start_date=monday_str,
                target_earnings_cents=target_cents,
                target_trips=target_trips or 30
            )
            self.db.add(goal)
        else:
            goal.target_earnings_cents = target_cents
            if target_trips:
                goal.target_trips = target_trips

        await self.db.commit()
        await self.db.refresh(goal)

        return {
            "week_start_date": goal.week_start_date,
            "target_earnings_rupees": round(goal.target_earnings_cents / 100, 2),
            "target_trips": goal.target_trips,
            "message": "Weekly executive earnings target saved."
        }

    # -------------------------------------------------------------------------
    # Feature 258: Incentive eligibility tracker
    # Feature 259: Incentive milestone progress
    # Feature 260: Bonus payout history
    # -------------------------------------------------------------------------
    async def get_incentive_overview(self, user_id_or_driver_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)

        # Only Admin-configured, persisted incentive progress is displayed.
        quests = (await self.db.execute(
            select(DriverIncentiveProgress).where(
                DriverIncentiveProgress.driver_id == driver.id
            ).order_by(DriverIncentiveProgress.expires_at.asc())
        )).scalars().all()
        milestones = []
        for quest in quests:
            pct = min(100.0, round(
                (int(quest.current_trips or 0) / max(1, int(quest.target_trips or 0))) * 100.0, 1
            ))
            milestones.append({
                "id": quest.id,
                "program_code": quest.program_code,
                "program_name": quest.program_name,
                "tier_name": quest.tier_name,
                "target_trips": quest.target_trips,
                "current_trips": quest.current_trips,
                "trips_remaining": max(0, quest.target_trips - quest.current_trips),
                "progress_percentage": pct,
                "reward_rupees": round(quest.reward_cents / 100, 2),
                "is_unlocked": quest.is_unlocked,
                "is_eligible": quest.is_eligible,
                "eligibility_notes": quest.eligibility_notes,
                "expires_at": quest.expires_at.isoformat(),
            })

        assignments = (await self.db.execute(
            select(RideAssignment).where(RideAssignment.driver_id == driver.id)
        )).scalars().all()
        accepted_offers = sum(1 for offer in assignments if offer.is_accepted is True)
        rejected_offers = sum(1 for offer in assignments if offer.is_accepted is False)
        decided_offers = accepted_offers + rejected_offers
        acceptance_rate = (
            accepted_offers / decided_offers * 100 if decided_offers else None
        )

        assigned_rides = (await self.db.execute(
            select(Ride).where(Ride.assigned_driver_id == driver.id)
        )).scalars().all()
        driver_cancelled = sum(
            1 for ride in assigned_rides
            if ride.status == "CANCELLED" and (ride.cancelled_by_role or "").upper() == "DRIVER"
        )
        cancellation_rate = (
            driver_cancelled / len(assigned_rides) * 100 if assigned_rides else None
        )

        active_incidents = int((await self.db.execute(
            select(func.count(IncidentReport.id))
            .join(Ride, IncidentReport.ride_id == Ride.id)
            .where(
                Ride.assigned_driver_id == driver.id,
                IncidentReport.status.in_(["OPEN", "INVESTIGATING", "ESCALATED"]),
            )
        )).scalar_one() or 0)

        cleanliness_average = (await self.db.execute(
            select(func.avg(DriverRating.cleanliness_score)).where(
                DriverRating.driver_id == driver.id
            )
        )).scalar_one()
        cleanliness_count = int((await self.db.execute(
            select(func.count(DriverRating.id)).where(DriverRating.driver_id == driver.id)
        )).scalar_one() or 0)
        cleanliness_average = float(cleanliness_average) if cleanliness_average is not None and cleanliness_count else None

        has_rating = int(driver.rating_count or 0) > 0 and driver.rating_average is not None
        rating_passed = bool(has_rating and driver.rating_average >= 4.85)
        acceptance_passed = acceptance_rate is not None and acceptance_rate >= 90.0
        cancellation_passed = cancellation_rate is not None and cancellation_rate <= 3.0
        safety_passed = active_incidents == 0
        cleanliness_passed = cleanliness_average is not None and cleanliness_average >= 4.90

        eligibility_checks = [
            {
                "criterion": "Minimum Rating Average", "required": ">= 4.85",
                "actual": f"{driver.rating_average:.2f}" if has_rating else "Not rated",
                "passed": rating_passed,
            },
            {
                "criterion": "Offer Acceptance Rate", "required": ">= 90.0%",
                "actual": f"{acceptance_rate:.1f}%" if acceptance_rate is not None else "Not available",
                "passed": acceptance_passed,
            },
            {
                "criterion": "Driver Cancellation Rate", "required": "<= 3.0%",
                "actual": f"{cancellation_rate:.1f}%" if cancellation_rate is not None else "Not available",
                "passed": cancellation_passed,
            },
            {
                "criterion": "Active Safety Violations", "required": "0 Active",
                "actual": str(active_incidents),
                "passed": safety_passed,
            },
            {
                "criterion": "Vehicle Cleanliness Score", "required": ">= 4.90",
                "actual": f"{cleanliness_average:.2f}" if cleanliness_average is not None else "Not available",
                "passed": cleanliness_passed,
            },
        ]

        bonus_entries = (await self.db.execute(
            select(DriverLedgerEntry).where(
                DriverLedgerEntry.driver_id == driver.id,
                DriverLedgerEntry.entry_type == "CREDIT",
                DriverLedgerEntry.category.in_(["INCENTIVE_BONUS", "SURGE_BONUS"]),
            ).order_by(DriverLedgerEntry.created_at.desc()).limit(100)
        )).scalars().all()
        bonus_history = [
            {
                "id": entry.id,
                "bonus_name": entry.description,
                "tier": None,
                "amount_rupees": round(entry.amount_cents / 100, 2),
                "paid_at": entry.created_at.strftime("%d %b %Y") if entry.created_at else None,
                "status": "CREDITED",
                "reference_no": entry.reference_id,
            }
            for entry in bonus_entries
        ]

        return {
            "driver_id": driver.id,
            "overall_incentive_eligibility": all(item["passed"] for item in eligibility_checks),
            "eligibility_checklist": eligibility_checks,
            "active_milestones": milestones,
            "bonus_history": bonus_history,
        }

    # -------------------------------------------------------------------------
    # Feature 261: Driver wallet ledger
    # -------------------------------------------------------------------------
    async def get_wallet_ledger(self, user_id_or_driver_id: str, limit: int = 50) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)

        # Authoritative driver ledger only (never merge commuter WalletTransaction entries)
        stmt = (
            select(DriverLedgerEntry)
            .where(DriverLedgerEntry.driver_id == driver.id)
            .order_by(DriverLedgerEntry.created_at.desc())
            .limit(limit)
        )
        res = await self.db.execute(stmt)
        entries = res.scalars().all()

        final_list: List[Dict[str, Any]] = [
            {
                "id": e.id,
                "entry_type": e.entry_type,
                "category": e.category,
                "amount_cents": e.amount_cents,
                "amount_rupees": round(e.amount_cents / 100, 2),
                "balance_after_cents": e.balance_after_cents,
                "balance_after_rupees": round(e.balance_after_cents / 100, 2),
                "reference_id": e.reference_id,
                "description": e.description,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in entries
        ]

        stmt_dw = select(DriverWallet).where(DriverWallet.driver_id == driver.id)
        d_wallet = (await self.db.execute(stmt_dw)).scalar_one_or_none()
        active_balance_cents = d_wallet.balance_cents if d_wallet else (driver.wallet_balance_cents or 0)

        return {
            "driver_id": driver.id,
            "currency": d_wallet.currency if d_wallet else "INR",
            "current_balance_cents": active_balance_cents,
            "current_balance_rupees": round(active_balance_cents / 100, 2),
            "entries_count": len(final_list),
            "ledger": final_list
        }

    # -------------------------------------------------------------------------
    # Feature 262: Payout account verification
    # Feature 263: Multiple payout accounts
    # Feature 264: Scheduled automatic payouts
    # Feature 265: Payout failure explanation
    # Feature 266: Payout reconciliation statement
    # -------------------------------------------------------------------------
    async def get_payout_accounts(self, user_id_or_driver_id: str) -> List[Dict[str, Any]]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        stmt = select(DriverPayoutAccount).where(
            or_(DriverPayoutAccount.driver_id == driver.id, DriverPayoutAccount.driver_id == user_id_or_driver_id)
        ).order_by(DriverPayoutAccount.is_primary.desc())
        res = await self.db.execute(stmt)
        accounts = res.scalars().all()

        return [
            {
                "id": a.id,
                "account_type": a.account_type,
                "bank_name": a.bank_name,
                "account_number_mask": a.account_number_mask,
                "ifsc_code": a.ifsc_code,
                "upi_vpa": None,
                "beneficiary_name": a.beneficiary_name,
                "verification_status": a.verification_status,
                "verification_method": a.verification_method,
                "verified_at": a.verified_at.isoformat() if a.verified_at else None,
                "rejection_reason": a.rejection_reason,
                "is_primary": a.is_primary,
                "created_at": a.created_at.isoformat()
            }
            for a in accounts
        ]

    async def add_payout_account(self, user_id_or_driver_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        acc_type = (data.get("account_type") or "BANK_ACCOUNT").strip().upper()
        ifsc = (data.get("ifsc_code") or data.get("routing_number") or "").strip().upper()
        raw_acc = (data.get("account_number") or "").strip()
        upi = (data.get("upi_vpa") or "").strip()
        holder = (data.get("beneficiary_name") or data.get("account_holder_name") or "").strip()
        if not holder:
            raise HTTPException(status_code=400, detail="Beneficiary/account-holder name is required; no default name is permitted.")

        # Determine Bank Name from IFSC or payload
        inferred_bank = data.get("bank_name")
        if not inferred_bank:
            if ifsc.startswith("HDFC"):
                inferred_bank = "HDFC Bank"
            elif ifsc.startswith("SBIN"):
                inferred_bank = "State Bank of India"
            elif ifsc.startswith("ICIC"):
                inferred_bank = "ICICI Bank"
            elif ifsc.startswith("PUNB") or ifsc.startswith("PNB"):
                inferred_bank = "Punjab National Bank"
            elif ifsc.startswith("AXIS") or ifsc.startswith("UTIB"):
                inferred_bank = "Axis Bank"
            elif ifsc.startswith("BARB"):
                inferred_bank = "Bank of Baroda"
            elif ifsc.startswith("KKBK"):
                inferred_bank = "Kotak Mahindra Bank"
            else:
                inferred_bank = "Scheduled Commercial Bank"

        # IFSC validation (RBI standard: 4 alphabets, 0, 6 characters or flexible pilot input)
        if acc_type == "BANK_ACCOUNT":
            import re
            if not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc):
                raise HTTPException(status_code=400, detail="Invalid IFSC code. Enter the 11-character RBI IFSC.")
            if not raw_acc.isdigit() or len(raw_acc) < 6 or len(raw_acc) > 25:
                raise HTTPException(status_code=400, detail="Account number must contain 6 to 25 digits.")
            acc_mask = f"******{raw_acc[-4:]}"
        else:
            import re
            if not re.fullmatch(r"[A-Za-z0-9._-]{2,256}@[A-Za-z][A-Za-z0-9.-]{1,63}", upi):
                raise HTTPException(status_code=400, detail="Invalid UPI ID format.")
            acc_mask = f"{'*' * max(4, len(upi) - 4)}{upi[-4:]}"
            inferred_bank = "UPI Instant Destination"

        # Check existing accounts to determine if first
        stmt = select(DriverPayoutAccount).where(DriverPayoutAccount.driver_id == driver.id)
        res = await self.db.execute(stmt)
        existing = res.scalars().all()
        is_first = len(existing) == 0

        from backend.infrastructure.security.payout_encryption import encrypt_payout_destination
        try:
            encrypted_account = encrypt_payout_destination(raw_acc) if acc_type == "BANK_ACCOUNT" else None
            encrypted_upi = encrypt_payout_destination(upi) if acc_type == "UPI" else None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Payout destination encryption is not configured; account registration is unavailable.") from exc

        acc = DriverPayoutAccount(
            driver_id=driver.id,
            account_type=acc_type,
            bank_name=inferred_bank,
            account_number_mask=acc_mask,
            account_number_encrypted=encrypted_account,
            upi_vpa_encrypted=encrypted_upi,
            ifsc_code=ifsc if acc_type == "BANK_ACCOUNT" else None,
            upi_vpa=None,
            beneficiary_name=holder,
            verification_status="PENDING_VERIFICATION",
            is_primary=False,
            penny_drop_reference=None,
        )

        self.db.add(acc)
        await self.db.commit()
        await self.db.refresh(acc)

        return {
            "id": acc.id,
            "account_type": acc.account_type,
            "account_number_mask": acc.account_number_mask,
            "bank_name": acc.bank_name,
            "verification_status": acc.verification_status,
            "is_primary": acc.is_primary,
            "message": "Payout destination registered and pending verification."
        }

    async def set_primary_payout_account(self, user_id_or_driver_id: str, account_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        stmt = select(DriverPayoutAccount).where(
            or_(DriverPayoutAccount.driver_id == driver.id, DriverPayoutAccount.driver_id == user_id_or_driver_id)
        )
        res = await self.db.execute(stmt)
        accounts = res.scalars().all()

        target = next((a for a in accounts if a.id == account_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Account not found.")
        if target.verification_status != "VERIFIED":
            raise HTTPException(
                status_code=400,
                detail=f"Only a verified payout account can be set as primary (current status: {target.verification_status}).",
            )

        for a in accounts:
            a.is_primary = (a.id == account_id)
        await self.db.commit()

        return {"success": True, "primary_account_id": target.id, "message": "Primary payout destination updated."}

    async def get_payout_schedule(self, user_id_or_driver_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        schedule_type = "WEEKLY"
        min_threshold_rupees = 500.0
        is_active = True

        if hasattr(DriverPayoutSchedule, "__tablename__"):
            stmt = select(DriverPayoutSchedule).where(DriverPayoutSchedule.driver_id == driver.id)
            res = await self.db.execute(stmt)
            sched = res.scalars().first()

            if not sched:
                sched = DriverPayoutSchedule(
                    driver_id=driver.id,
                    schedule_type="WEEKLY",
                    min_threshold_cents=50000,
                    is_active=True
                )
                self.db.add(sched)
                await self.db.commit()
                await self.db.refresh(sched)

            schedule_type = sched.schedule_type
            min_threshold_rupees = round(sched.min_threshold_cents / 100, 2)
            is_active = sched.is_active

        return {
            "schedule_type": schedule_type,
            "min_threshold_rupees": min_threshold_rupees,
            "is_active": is_active,
            "payout_timing_disclosure": "Weekly automated settlements are processed every Monday at 06:00 AM IST via RBI NEFT/RTGS.",
            "next_settlement_date": (datetime.now(timezone.utc) + timedelta(days=(7 - datetime.now(timezone.utc).weekday()))).strftime("%Y-%m-%d 06:00 AM IST")
        }

    async def update_payout_schedule(self, user_id_or_driver_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        stype = data.get("schedule_type", "WEEKLY").upper()
        thresh_rupees = data.get("min_threshold_rupees", 500.0)
        is_active = data.get("is_active", True)

        if hasattr(DriverPayoutSchedule, "__tablename__"):
            stmt = select(DriverPayoutSchedule).where(DriverPayoutSchedule.driver_id == driver.id)
            res = await self.db.execute(stmt)
            sched = res.scalars().first()

            if not sched:
                sched = DriverPayoutSchedule(
                    driver_id=driver.id,
                    schedule_type=stype,
                    min_threshold_cents=int(thresh_rupees * 100),
                    is_active=is_active
                )
                self.db.add(sched)
            else:
                sched.schedule_type = stype
                sched.min_threshold_cents = int(thresh_rupees * 100)
                sched.is_active = is_active

            await self.db.commit()

        return {"success": True, "schedule_type": stype, "message": "Automated payout schedule updated."}

    async def get_payout_reconciliation(self, user_id_or_driver_id: str, period: Optional[str] = None) -> List[Dict[str, Any]]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        if not hasattr(DriverPayoutReconciliation, "__tablename__"):
            return []

        stmt = select(DriverPayoutReconciliation).where(DriverPayoutReconciliation.driver_id == driver.id).order_by(DriverPayoutReconciliation.generated_at.desc())
        res = await self.db.execute(stmt)
        records = res.scalars().all()

        return [
            {
                "id": r.id,
                "settlement_period": r.settlement_period,
                "gross_earnings_rupees": round(r.gross_earnings_cents / 100, 2),
                "platform_commission_rupees": round(r.platform_commission_cents / 100, 2),
                "tax_withheld_tds_rupees": round(r.tax_withheld_tds_cents / 100, 2),
                "net_transferred_rupees": round(r.net_transferred_cents / 100, 2),
                "bank_utr": r.bank_utr,
                "status": r.status,
                "failure_code": r.failure_code,
                "failure_explanation": r.failure_explanation,
                "generated_at": r.generated_at.isoformat() if r.generated_at else None,
                "actionable_resolution": "Update your IFSC in Saved Accounts and trigger instant retry." if r.status == "FAILED" else None
            }
            for r in records
        ]

    # -------------------------------------------------------------------------
    # Feature 267: Tax document download
    # -------------------------------------------------------------------------
    async def get_tax_documents(self, user_id_or_driver_id: str, financial_year: str = "2025-26") -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        try:
            start_year = int(str(financial_year).split("-")[0])
        except (TypeError, ValueError):
            start_year = datetime.now(timezone.utc).year
        fy_start = datetime(start_year, 4, 1, tzinfo=timezone.utc)
        fy_end = datetime(start_year + 1, 4, 1, tzinfo=timezone.utc)

        reconciliations = (await self.db.execute(
            select(DriverPayoutReconciliation).where(
                DriverPayoutReconciliation.driver_id == driver.id,
                DriverPayoutReconciliation.created_at >= fy_start,
                DriverPayoutReconciliation.created_at < fy_end,
            )
        )).scalars().all()
        gross_cents = sum(int(r.gross_fare_cents or 0) for r in reconciliations)
        tds_cents = sum(int(r.tds_deducted_cents or 0) for r in reconciliations)
        if gross_cents == 0:
            gross_cents = (await self.db.execute(
                select(func.coalesce(func.sum(DriverLedgerEntry.amount_cents), 0)).where(
                    DriverLedgerEntry.driver_id == driver.id,
                    DriverLedgerEntry.entry_type == "CREDIT",
                    DriverLedgerEntry.created_at >= fy_start,
                    DriverLedgerEntry.created_at < fy_end,
                )
            )).scalar_one() or 0

        forms = [
            {
                "form_code": "ANNUAL_EARNINGS_STATEMENT",
                "title": f"Comprehensive Financial Statement ({financial_year})",
                "download_format": "PDF/CSV",
                "status": "AVAILABLE" if gross_cents > 0 else "NOT_GENERATED"
            }
        ]
        if tds_cents > 0:
            forms.insert(0, {
                "form_code": "FORM_16A_SUMMARY",
                "title": f"TDS Certificate Form 16A Summary ({financial_year})",
                "download_format": "PDF",
                "status": "AVAILABLE"
            })

        return {
            "financial_year": financial_year,
            "deductor": {
                "entity_name": "E-Rickshaw Mobility India",
                "tan": None,
                "pan": None,
                "gstin": None
            },
            "deductee": {
                "driver_name": driver.user.full_name if driver.user else "Registered Driver",
                "pan": getattr(driver, "pan_number", None),
                "driver_id": driver.id
            },
            "tax_deductions_summary": {
                "section": "194C (Contracts & Transport Services)",
                "applicable_tds_rate_percentage": round((tds_cents / gross_cents) * 100, 2) if gross_cents > 0 and tds_cents > 0 else 0.0,
                "total_gross_paid_rupees": round(gross_cents / 100.0, 2),
                "total_tds_withheld_rupees": round(tds_cents / 100.0, 2),
                "deposited_with_central_government": tds_cents > 0
            },
            "available_forms": forms
        }

    # -------------------------------------------------------------------------
    # Feature 268: Driver expense log
    # Feature 269: Fuel or charging expense capture
    # -------------------------------------------------------------------------
    async def log_expense(self, user_id_or_driver_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        cat = data.get("category", "OTHER").upper()
        amt_rupees = float(data.get("amount_rupees", 0.0))
        if amt_rupees <= 0:
            raise HTTPException(status_code=400, detail="Expense amount must be greater than zero.")

        expense = DriverOperatingExpense(
            driver_id=driver.id,
            category=cat,
            amount_cents=int(amt_rupees * 100),
            liters_or_kwh=data.get("liters_or_kwh"),
            unit_rate_cents=int(float(data.get("unit_rate_rupees", 0)) * 100) if data.get("unit_rate_rupees") else None,
            odometer_km=data.get("odometer_km"),
            station_or_vendor=data.get("station_or_vendor", "City Fuel / Charging Facility"),
            receipt_photo_url=data.get("receipt_photo_url"),
            notes=data.get("notes")
        )
        self.db.add(expense)
        await self.db.commit()
        await self.db.refresh(expense)

        return {
            "id": expense.id,
            "category": expense.category,
            "amount_rupees": round(expense.amount_cents / 100, 2),
            "recorded_at": expense.recorded_at.isoformat(),
            "station_or_vendor": expense.station_or_vendor,
            "message": "Operational expense logged for tax deduction."
        }

    async def get_expenses(self, user_id_or_driver_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        stmt = (
            select(DriverOperatingExpense)
            .where(DriverOperatingExpense.driver_id == driver.id)
            .order_by(DriverOperatingExpense.recorded_at.desc())
        )
        res = await self.db.execute(stmt)
        expenses = res.scalars().all()

        total_cents = sum(e.amount_cents for e in expenses)
        fuel_cents = sum(e.amount_cents for e in expenses if e.category in ["FUEL", "EV_CHARGING"])
        maint_cents = sum(e.amount_cents for e in expenses if e.category == "MAINTENANCE")

        return {
            "total_expenses_cents": total_cents,
            "total_expenses_rupees": round(total_cents / 100, 2),
            "fuel_charging_rupees": round(fuel_cents / 100, 2),
            "maintenance_rupees": round(maint_cents / 100, 2),
            "items": [
                {
                    "id": e.id,
                    "category": e.category,
                    "amount_rupees": round(e.amount_cents / 100, 2),
                    "liters_or_kwh": e.liters_or_kwh,
                    "odometer_km": e.odometer_km,
                    "station_or_vendor": e.station_or_vendor,
                    "receipt_photo_url": e.receipt_photo_url,
                    "notes": e.notes,
                    "recorded_at": e.recorded_at.isoformat()
                }
                for e in expenses
            ]
        }

    # -------------------------------------------------------------------------
    # Feature 270: Earnings export to CSV
    # -------------------------------------------------------------------------
    async def export_earnings_csv(self, user_id_or_driver_id: str) -> str:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        stmt = select(Ride).where(Ride.assigned_driver_id == driver.id, Ride.status == "COMPLETED").order_by(Ride.completed_at.desc())
        res = await self.db.execute(stmt)
        rides = res.scalars().all()

        output = io.StringIO()
        from backend.application.services.commission_service import CommissionService
        writer = csv.writer(output)
        writer.writerow(["Ride ID", "Date", "Pickup Address", "Destination Address", "Gross Fare (INR)", "Commission (INR)", "Net Fare (INR)", "Tip (INR)", "Status"])

        for r in rides:
            gross_cents = r.final_fare_cents or 0
            snap = await CommissionService.calculate_for_ride(
                self.db,
                gross_cents=gross_cents,
                category_id=getattr(r, "vehicle_category_id", None),
                effective_at=getattr(r, "completed_at", None) or getattr(r, "requested_at", None),
                calculation_basis="CSV_EXPORT",
            )
            gross = round(gross_cents / 100, 2)
            comm = round(snap.commission_cents / 100, 2)
            net = round(snap.net_cents / 100, 2)
            tip = round((getattr(r, "tip_cents", 0) or 0) / 100, 2)
            date_str = r.completed_at.strftime("%Y-%m-%d %H:%M") if r.completed_at else "N/A"
            writer.writerow([r.id, date_str, r.pickup_address, r.destination_address, gross, comm, net, tip, r.status])

        return output.getvalue()

    # -------------------------------------------------------------------------
    # Feature 273: Driver availability forecast
    # Feature 274: Earnings comparison by service zone
    # -------------------------------------------------------------------------
    async def get_forecast_and_zones(self, user_id_or_driver_id: str) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        return {
            "driver_id": driver.id,
            "weekly_demand_forecast": DEMAND_FORECAST_DAYS,
            "service_zones_comparison": LUXURY_SERVICE_ZONES,
            "best_earning_window": "Friday & Saturday Evenings in Diplomatic & Coastal Corridors (Expected 2.2x Surge)"
        }

    # -------------------------------------------------------------------------
    # Feature 275: Driver financial support request
    # -------------------------------------------------------------------------
    async def request_financial_support(self, user_id_or_driver_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        stype = data.get("support_type", "EMERGENCY_REPAIR").upper()
        amt_rupees = float(data.get("amount_rupees", 0))
        reason = data.get("reason", "").strip()
        weeks = int(data.get("repayment_terms_weeks", 4))

        if amt_rupees < 1000 or amt_rupees > 50000:
            raise HTTPException(status_code=400, detail="Support request amount must be between ₹1,000 and ₹50,000.")
        if not reason:
            raise HTTPException(status_code=400, detail="Please state the specific reason for financial assistance.")

        import uuid
        req = DriverFinancialSupportRequest(
            id=str(uuid.uuid4()),
            driver_id=driver.id,
            support_type=stype,
            amount_cents=int(amt_rupees * 100),
            reason=reason,
            repayment_terms_weeks=weeks,
            status="REQUESTED"
        )
        self.db.add(req)
        await self.db.commit()
        await self.db.refresh(req)

        return {
            "id": req.id,
            "status": req.status,
            "support_type": req.support_type,
            "amount_rupees": round(req.amount_cents / 100, 2),
            "repayment_terms_weeks": getattr(req, "repayment_terms_weeks", weeks),
            "message": "Financial support request submitted to Chauffeur Welfare Board for expedited review."
        }

    async def list_financial_support_requests(self, user_id_or_driver_id: str) -> List[Dict[str, Any]]:
        driver = await self._get_driver_profile(user_id_or_driver_id)
        stmt = (
            select(DriverFinancialSupportRequest)
            .where(DriverFinancialSupportRequest.driver_id == driver.id)
            .order_by(DriverFinancialSupportRequest.created_at.desc())
        )
        res = await self.db.execute(stmt)
        requests = res.scalars().all()

        return [
            {
                "id": r.id,
                "support_type": r.support_type,
                "amount_rupees": round(r.amount_cents / 100, 2),
                "reason": r.reason,
                "repayment_terms_weeks": getattr(r, "repayment_terms_weeks", 4),
                "status": r.status,
                "admin_notes": getattr(r, "admin_notes", None),
                "created_at": r.created_at.isoformat() if r.created_at else None
            }
            for r in requests
        ]
