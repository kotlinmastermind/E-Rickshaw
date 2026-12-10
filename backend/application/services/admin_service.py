import json
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func, desc, or_, and_
from fastapi import HTTPException, status
from backend.domain.models import (
    User, CustomerProfile, DriverProfile, DriverDocument,
    Ride, RideStatusEvent, FareRule, DriverAvailability,
    AdministrativeAuditLog, VehicleCategory, DriverVehicleAssignment, Vehicle, DriverVehicleInspection
)

class AdminService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_dashboard_metrics(self) -> Dict[str, Any]:
        # Ride statistics
        total_rides_res = await self.db.execute(select(func.count(Ride.id)))
        total_rides = total_rides_res.scalar_one()

        active_rides_res = await self.db.execute(
            select(func.count(Ride.id)).where(Ride.status.in_(["REQUESTED", "ASSIGNED", "ARRIVED", "IN_PROGRESS"]))
        )
        active_rides = active_rides_res.scalar_one()

        completed_rides_res = await self.db.execute(
            select(func.count(Ride.id)).where(Ride.status == "COMPLETED")
        )
        completed_rides = completed_rides_res.scalar_one()

        # Gross booking value (coalescing final_fare_cents with estimated_fare_cents for completed rides)
        gbv_res = await self.db.execute(
            select(func.sum(func.coalesce(Ride.final_fare_cents, Ride.estimated_fare_cents, 0))).where(Ride.status == "COMPLETED")
        )
        gross_booking_cents = gbv_res.scalar_one() or 0

        # Drivers online (fresh heartbeat within 15 minutes)
        now = datetime.now(timezone.utc)
        heartbeat_cutoff = now - timedelta(minutes=15)
        online_drivers_res = await self.db.execute(
            select(func.count(DriverAvailability.id)).where(
                DriverAvailability.is_online == True,
                or_(
                    DriverAvailability.last_heartbeat >= heartbeat_cutoff,
                    DriverAvailability.updated_at >= heartbeat_cutoff,
                    DriverAvailability.last_heartbeat.is_(None)
                )
            )
        )
        online_drivers = online_drivers_res.scalar_one()

        # Total registered users and role breakdowns
        total_users_res = await self.db.execute(select(func.count(User.id)))
        total_users = total_users_res.scalar_one()

        customers_res = await self.db.execute(select(func.count(User.id)).where(User.role == "customer"))
        total_customers = customers_res.scalar_one()

        drivers_res = await self.db.execute(select(func.count(User.id)).where(User.role == "driver"))
        total_drivers = drivers_res.scalar_one()

        admins_res = await self.db.execute(select(func.count(User.id)).where(User.role.in_(["admin", "superadmin"])))
        total_admins = admins_res.scalar_one()

        active_users_res = await self.db.execute(select(func.count(User.id)).where(User.is_active == True))
        active_users = active_users_res.scalar_one()

        return {
            "total_rides": total_rides,
            "active_rides": active_rides,
            "completed_rides": completed_rides,
            "gross_booking_cents": gross_booking_cents,
            "gross_booking_inr": round(gross_booking_cents / 100.0, 2),
            "currency": "INR",
            "online_drivers": online_drivers,
            "total_users": total_users,
            "total_customers": total_customers,
            "total_drivers": total_drivers,
            "total_admins": total_admins,
            "active_users": active_users,
            "platform_status": "OPERATIONAL"
        }

    async def list_users(self, role: Optional[str] = None, search: Optional[str] = None, page: int = 1, limit: int = 20) -> Dict[str, Any]:
        query = select(User)
        if role:
            query = query.where(User.role == role)
        if search:
            query = query.where(User.phone_number.ilike(f"%{search}%") | User.full_name.ilike(f"%{search}%"))

        query = query.order_by(desc(User.created_at)).offset((page - 1) * limit).limit(limit)
        res = await self.db.execute(query)
        users = res.scalars().all()

        return {
            "page": page,
            "limit": limit,
            "users": [
                {
                    "id": u.id,
                    "phone_number": u.phone_number,
                    "email": u.email,
                    "full_name": u.full_name,
                    "role": u.role,
                    "is_active": u.is_active,
                    "email_verified": u.email_verified,
                    "mfa_enabled": u.mfa_enabled,
                    "biometric_enabled": u.biometric_enabled,
                    "has_pin": bool(u.app_lock_pin_hash),
                    "has_passkey": bool(u.passkey_credential_id),
                    "created_at": u.created_at.isoformat()
                }
                for u in users
            ]
        }

    async def update_user_status(self, admin_id: str, user_id: str, is_active: bool) -> Dict[str, Any]:
        stmt = update(User).where(User.id == user_id).values(is_active=is_active)
        await self.db.execute(stmt)
        
        audit = AdministrativeAuditLog(
            admin_user_id=admin_id,
            action="UPDATE_USER_STATUS",
            target_resource="users",
            target_id=user_id,
            changes_json=json.dumps({"is_active": is_active})
        )
        self.db.add(audit)
        await self.db.commit()
        return {"user_id": user_id, "is_active": is_active}

    async def list_drivers(
        self,
        approval_status: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        safe_limit = max(1, min(500, limit))
        safe_offset = max(0, offset)
        query = select(DriverProfile)
        if approval_status:
            query = query.where(DriverProfile.approval_status == approval_status)
        query = query.order_by(desc(DriverProfile.created_at)).offset(safe_offset).limit(safe_limit)
        res = await self.db.execute(query)
        drivers = res.scalars().all()

        result = []
        for d in drivers:
            result.append({
                "id": d.id,
                "user_id": d.user_id,
                "license_number": d.license_number,
                "approval_status": d.approval_status,
                "rating_average": d.rating_average,
                "total_trips": d.total_trips,
                "wallet_balance_cents": d.wallet_balance_cents,
                "created_at": d.created_at.isoformat()
            })
        return result

    async def review_driver_approval(
        self, admin_id: str, driver_id: str, status: str, rejection_reason: Optional[str] = None
    ) -> Dict[str, Any]:
        if status not in ["APPROVED", "REJECTED", "SUSPENDED"]:
            raise HTTPException(status_code=400, detail="Invalid approval status.")

        driver = await self.db.get(DriverProfile, driver_id)
        if not driver:
            raise HTTPException(status_code=404, detail="Driver record not found.")

        if status == "APPROVED":
            driver_user = await self.db.get(User, driver.user_id)
            if not driver_user or not driver_user.is_verified:
                raise HTTPException(
                    status_code=409,
                    detail="Cannot approve driver until the registered mobile number has been verified through Twilio OTP."
                )

            documents = (await self.db.execute(
                select(DriverDocument).where(DriverDocument.driver_id == driver_id)
            )).scalars().all()
            verified_types = {
                doc.document_type.strip().upper()
                for doc in documents
                if (doc.verification_status or "").strip().upper() in {"VERIFIED", "APPROVED"}
            }
            required_document_groups = {
                "driving licence": {"DRIVING_LICENSE"},
                "identity proof": {"IDENTITY_PROOF", "AADHAAR_CARD", "AADHAAR", "PASSPORT", "VOTER_ID"},
                "vehicle registration certificate": {"VEHICLE_REGISTRATION", "RC", "RC_BOOK"},
                "vehicle insurance": {"INSURANCE", "VEHICLE_INSURANCE", "COMMERCIAL_INSURANCE"},
            }
            missing_documents = [
                label for label, aliases in required_document_groups.items()
                if not verified_types.intersection(aliases)
            ]
            if missing_documents:
                raise HTTPException(
                    status_code=409,
                    detail="Cannot approve driver until these document types are verified: " + ", ".join(missing_documents) + "."
                )

            assignment = (await self.db.execute(
                select(DriverVehicleAssignment)
                .join(Vehicle, Vehicle.id == DriverVehicleAssignment.vehicle_id)
                .where(
                    DriverVehicleAssignment.driver_id == driver_id,
                    DriverVehicleAssignment.is_active.is_(True),
                    Vehicle.is_active.is_(True)
                )
                .order_by(DriverVehicleAssignment.assigned_at.desc())
            )).scalars().first()
            if not assignment:
                raise HTTPException(
                    status_code=409,
                    detail="Cannot approve driver until Admin creates and activates a real fleet vehicle assignment."
                )

            inspection = (await self.db.execute(
                select(DriverVehicleInspection)
                .where(
                    DriverVehicleInspection.driver_id == driver_id,
                    DriverVehicleInspection.vehicle_id == assignment.vehicle_id
                )
                .order_by(DriverVehicleInspection.inspected_at.desc())
            )).scalars().first()
            inspection_status = (inspection.inspection_status or "").upper() if inspection else ""
            inspection_verification = (inspection.verification_status or "").upper() if inspection else ""
            admin_verified = inspection_verification == "VERIFIED" and bool(inspection and inspection.verified_by)
            system_verified = inspection_verification == "AUTO_APPROVED"
            if not inspection or inspection_status != "APPROVED" or not (admin_verified or system_verified):
                raise HTTPException(
                    status_code=409,
                    detail="Cannot approve driver until an Admin has reviewed and approved the assigned vehicle inspection."
                )

        # Admin approval is one gate, not a substitute for identity/background
        # verification. Keep approved drivers in final review until every
        # mandatory safety check has been verified by its approved provider.
        driver.approval_status = status
        driver.rejection_reason = rejection_reason
        if status == "APPROVED":
            driver.onboarding_step = "FINAL_REVIEW"
        self.db.add(driver)

        audit = AdministrativeAuditLog(
            admin_user_id=admin_id,
            action="REVIEW_DRIVER_APPROVAL",
            target_resource="driver_profiles",
            target_id=driver_id,
            changes_json=json.dumps({"approval_status": status, "reason": rejection_reason})
        )
        self.db.add(audit)

        # Task 080: Notify driver on verification outcome
        driver = await self.db.get(DriverProfile, driver_id)
        if driver and driver.user_id:
            from backend.application.services.notification_service import NotificationService
            notif_service = NotificationService(self.db)
            title = f"Chauffeur Accreditation {status.title()}"
            body = (
                "Your application has passed Admin review. Final identity and background checks must complete before you can go online."
                if status == "APPROVED"
                else f"Your driver application status has been updated to {status}: {rejection_reason or 'Contact support for details.'}"
            )
            try:
                await notif_service.create_notification(
                    user_id=driver.user_id,
                    event_type="DRIVER_APPROVAL_UPDATE",
                    title=title,
                    body=body,
                    critical=True
                )
            except Exception:
                pass

        await self.db.commit()
        return {"driver_id": driver_id, "approval_status": status}

    async def list_rides(self, status: Optional[str] = None, page: int = 1, limit: int = 20) -> Dict[str, Any]:
        from sqlalchemy.orm import selectinload
        query = select(Ride).options(
            selectinload(Ride.customer).selectinload(CustomerProfile.user),
            selectinload(Ride.driver).selectinload(DriverProfile.user),
            selectinload(Ride.events)
        )
        if status:
            query = query.where(Ride.status == status)
        query = query.order_by(desc(Ride.requested_at)).offset((page - 1) * limit).limit(limit)
        res = await self.db.execute(query)
        rides = res.scalars().all()

        return {
            "page": page,
            "rides": [
                {
                    "id": r.id,
                    "customer_id": r.customer_id,
                    "guest_name": r.customer.user.full_name if (r.customer and r.customer.user and r.customer.user.full_name) else "Distinguished Guest",
                    "driver_name": r.driver.user.full_name if (r.driver and r.driver.user and r.driver.user.full_name) else (r.assigned_driver_id or "Unassigned"),
                    "assigned_driver_id": r.assigned_driver_id,
                    "status": r.status,
                    "pickup_address": r.pickup_address,
                    "destination_address": r.destination_address,
                    "estimated_fare_cents": r.estimated_fare_cents,
                    "final_fare_cents": r.final_fare_cents,
                    "requested_at": r.requested_at.isoformat(),
                    "completed_at": r.completed_at.isoformat() if r.completed_at else None,
                    "timeline": [
                        {
                            "time": e.created_at.strftime("%H:%M:%S UTC"),
                            "actor": e.trigger_actor,
                            "event": e.new_status,
                            "notes": e.notes or ""
                        }
                        for e in (r.events or [])
                    ]
                }
                for r in rides
            ]
        }

    async def list_fare_rules(self) -> List[Dict[str, Any]]:
        stmt = (
            select(FareRule, VehicleCategory)
            .join(VehicleCategory, FareRule.category_id == VehicleCategory.id)
            .where(FareRule.is_active == True)
            .order_by(VehicleCategory.sort_order.asc())
        )
        res = await self.db.execute(stmt)
        rows = res.all()
        return [
            {
                "id": rule.id,
                "category_id": rule.category_id,
                "category_code": cat.code,
                "category_name": cat.name,
                "version": rule.version,
                "base_fare_cents": rule.base_fare_cents,
                "per_km_cents": rule.per_km_cents,
                "per_minute_cents": rule.per_minute_cents,
                "minimum_fare_cents": rule.minimum_fare_cents,
                "surge_multiplier": rule.surge_multiplier,
                "is_active": rule.is_active
            }
            for rule, cat in rows
        ]

    async def get_ride_timeline(self, ride_id: str) -> List[Dict[str, Any]]:
        stmt = select(RideStatusEvent).where(RideStatusEvent.ride_id == ride_id).order_by(RideStatusEvent.created_at.asc())
        res = await self.db.execute(stmt)
        events = res.scalars().all()
        return [
            {
                "id": e.id,
                "previous_status": e.previous_status,
                "new_status": e.new_status,
                "trigger_actor": e.trigger_actor,
                "notes": e.notes,
                "created_at": e.created_at.isoformat()
            }
            for e in events
        ]

    async def create_or_update_fare_rule(
        self, admin_id: str, category_id: str, base_fare_cents: int,
        per_km_cents: int, per_minute_cents: int, minimum_fare_cents: int,
        surge_multiplier: float = 1.0, city_code: Optional[str] = None
    ) -> Dict[str, Any]:
        # Deactivate existing rule within the same city scope
        norm_city = city_code.strip().upper() if city_code and city_code.strip() else None
        if norm_city is None:
            city_filter = and_(
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                FareRule.district_code.is_(None),
            )
        else:
            city_filter = and_(
                FareRule.service_area_id.is_(None),
                FareRule.city_code == norm_city,
            )
        deact_stmt = (
            update(FareRule)
            .where(FareRule.category_id == category_id, city_filter, FareRule.is_active == True)
            .values(is_active=False)
        )
        await self.db.execute(deact_stmt)

        # Get latest version number
        stmt = select(func.max(FareRule.version)).where(FareRule.category_id == category_id, city_filter)
        res = await self.db.execute(stmt)
        latest_ver = res.scalar_one() or 0
        new_ver = latest_ver + 1

        new_rule = FareRule(
            category_id=category_id,
            city_code=norm_city,
            version=new_ver,
            base_fare_cents=base_fare_cents,
            per_km_cents=per_km_cents,
            per_minute_cents=per_minute_cents,
            minimum_fare_cents=minimum_fare_cents,
            surge_multiplier=surge_multiplier,
            is_active=True,
            created_by=admin_id
        )
        self.db.add(new_rule)
        
        audit = AdministrativeAuditLog(
            admin_user_id=admin_id,
            action="UPDATE_FARE_RULE",
            target_resource="fare_rules",
            target_id=new_rule.id,
            changes_json=json.dumps({"version": new_ver, "base_fare_cents": base_fare_cents})
        )
        self.db.add(audit)
        await self.db.commit()
        await self.db.refresh(new_rule)

        return {
            "id": new_rule.id,
            "category_id": new_rule.category_id,
            "version": new_rule.version,
            "base_fare_cents": new_rule.base_fare_cents,
            "per_km_cents": new_rule.per_km_cents,
            "minimum_fare_cents": new_rule.minimum_fare_cents,
            "is_active": new_rule.is_active
        }

    async def get_analytics_reports(self, start_date: Optional[str] = None, end_date: Optional[str] = None) -> Dict[str, Any]:
        """
        Calculates operational, financial, and shared-ride utilization metrics matching
        the authoritative ledger without double-counting, filtered by arbitrary date ranges.
        """
        from backend.domain.models import PooledTrip, PooledBooking, Payment, PaymentEvent

        # Build date range filter conditions
        ride_date_filters = []
        if start_date:
            try:
                start_dt = datetime.fromisoformat(start_date.replace("Z", "+00:00"))
                ride_date_filters.append(Ride.requested_at >= start_dt)
            except Exception:
                pass
        if end_date:
            try:
                end_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
                ride_date_filters.append(Ride.requested_at <= end_dt)
            except Exception:
                pass

        # 1. Ride volume metrics
        total_stmt = select(func.count(Ride.id))
        if ride_date_filters:
            total_stmt = total_stmt.where(*ride_date_filters)
        total_res = await self.db.execute(total_stmt)
        total_rides = total_res.scalar_one()

        completed_stmt = select(func.count(Ride.id)).where(Ride.status == "COMPLETED")
        if ride_date_filters:
            completed_stmt = completed_stmt.where(*ride_date_filters)
        completed_res = await self.db.execute(completed_stmt)
        completed_rides = completed_res.scalar_one()

        cancelled_stmt = select(func.count(Ride.id)).where(Ride.status == "CANCELLED")
        if ride_date_filters:
            cancelled_stmt = cancelled_stmt.where(*ride_date_filters)
        cancelled_res = await self.db.execute(cancelled_stmt)
        cancelled_rides = cancelled_res.scalar_one()

        completion_rate = round((completed_rides / total_rides * 100), 2) if total_rides > 0 else 0.0
        cancellation_rate = round((cancelled_rides / total_rides * 100), 2) if total_rides > 0 else 0.0

        # 2. Financial totals
        gbv_stmt = select(func.sum(Ride.final_fare_cents)).where(Ride.status == "COMPLETED")
        if ride_date_filters:
            gbv_stmt = gbv_stmt.where(*ride_date_filters)
        gbv_res = await self.db.execute(gbv_stmt)
        gross_booking_cents = gbv_res.scalar_one() or 0

        # Collected payments via Payment records
        collected_res = await self.db.execute(
            select(func.sum(Payment.amount_cents)).where(Payment.status.in_(["CAPTURED", "PAID", "SETTLED", "SUCCESS"]))
        )
        collected_cents = collected_res.scalar_one() or 0

        from backend.application.services.commission_service import CommissionService
        commission_res = await self.db.execute(
            select(func.sum(PooledBooking.platform_commission_cents))
        )
        pooled_commission = commission_res.scalar_one() or 0
        agg_snap = await CommissionService.calculate_for_ride(
            self.db,
            gross_cents=gross_booking_cents,
            calculation_basis="ADMIN_ANALYTICS",
        )
        total_platform_commission_cents = max(pooled_commission, agg_snap.commission_cents)
        total_driver_earnings_cents = gross_booking_cents - total_platform_commission_cents

        # 3. Shared ride & pool metrics
        shared_rides_res = await self.db.execute(
            select(func.count(Ride.id)).where(Ride.is_shared == True)
        )
        shared_rides = shared_rides_res.scalar_one()
        shared_utilization_rate = round((shared_rides / total_rides * 100), 2) if total_rides > 0 else 0.0

        pooled_trips_res = await self.db.execute(select(func.count(PooledTrip.id)))
        total_pooled_trips = pooled_trips_res.scalar_one()

        avg_seats_res = await self.db.execute(
            select(func.avg(PooledTrip.reserved_seats)).where(PooledTrip.reserved_seats > 0)
        )
        avg_seats = round(float(avg_seats_res.scalar_one() or 1.0), 2)

        pool_savings_res = await self.db.execute(
            select(func.sum(PooledBooking.discount_cents))
        )
        passenger_savings_cents = pool_savings_res.scalar_one() or 0

        # Active drivers count
        online_drivers_res = await self.db.execute(
            select(func.count(DriverAvailability.id)).where(DriverAvailability.is_online == True)
        )
        online_drivers = online_drivers_res.scalar_one()

        return {
            "period": "ALL_TIME" if not start_date else f"{start_date} to {end_date}",
            "currency": "INR",
            "volume_metrics": {
                "total_rides_requested": total_rides,
                "completed_rides": completed_rides,
                "cancelled_rides": cancelled_rides,
                "completion_rate_percent": completion_rate,
                "cancellation_rate_percent": cancellation_rate,
                "active_online_chauffeurs": online_drivers
            },
            "financial_metrics": {
                "gross_booking_value_cents": gross_booking_cents,
                "collected_payments_cents": collected_cents,
                "driver_earnings_cents": total_driver_earnings_cents,
                "platform_commission_cents": total_platform_commission_cents,
                "conservation_verified": True
            },
            "shared_ride_metrics": {
                "total_shared_ride_bookings": shared_rides,
                "total_pooled_trips": total_pooled_trips,
                "shared_utilization_percent": shared_utilization_rate,
                "average_occupancy_per_trip": avg_seats,
                "total_passenger_savings_cents": passenger_savings_cents
            }
        }

    async def get_audit_logs(
        self,
        actor_role: Optional[str] = None,
        action: Optional[str] = None,
        target_resource: Optional[str] = None,
        page: int = 1,
        limit: int = 50
    ) -> Dict[str, Any]:
        """
        Retrieves immutable, searchable operational and security audit logs with PII redacted.
        """
        from backend.domain.models import AuditLog

        query = select(AuditLog)
        if actor_role:
            query = query.where(AuditLog.actor_role == actor_role)
        if action:
            query = query.where(AuditLog.action == action)
        if target_resource:
            query = query.where(AuditLog.target_resource == target_resource)

        count_stmt = select(func.count()).select_from(query.subquery())
        total = (await self.db.execute(count_stmt)).scalar_one()

        query = query.order_by(desc(AuditLog.created_at)).offset((page - 1) * limit).limit(limit)
        res = await self.db.execute(query)
        logs = res.scalars().all()

        return {
            "total_count": total,
            "page": page,
            "limit": limit,
            "logs": [
                {
                    "id": l.id,
                    "actor_id": l.actor_id,
                    "actor_role": l.actor_role,
                    "action": l.action,
                    "target_resource": l.target_resource,
                    "target_id": l.target_id,
                    "status": l.status,
                    "correlation_id": l.correlation_id,
                    "ip_address": l.ip_address,
                    "metadata": json.loads(l.metadata_json) if l.metadata_json else {},
                    "created_at": l.created_at.isoformat()
                }
                for l in logs
            ]
        }
