import uuid
import json
from typing import Annotated, Optional, List, Dict, Any, Literal
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Depends, Query, HTTPException, status, Request, File, UploadFile
from pydantic import BaseModel, Field, ConfigDict, model_validator
from sqlalchemy import select, desc, func, or_, and_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from backend.infrastructure.database.session import get_db
from backend.api.deps import get_current_admin, get_current_super_admin
from backend.domain.state_machine.ride_state_machine import ACTIVE_RIDE_STATUSES
from backend.domain.models import (
    User, Session, DriverProfile, CustomerProfile, Ride, VehicleCategory,
    DriverAvailability, DriverLocation, FareRule, Vehicle, DriverVehicleAssignment, DriverDocument,
    AdministrativeAuditLog, CustomerKycDocument, CustomerKycAuditLog, GeofenceZone, RideAssignment,
    MultiCityOperatingConfig, AuditLog, AdminInvitation, AdminRole, AdminUserRole,
    SupportTicket, SupportMessage
)
from backend.infrastructure.security.crypto import create_jwt_token, decode_jwt_token,hash_secret , verify_password
from backend.application.services.admin_service import AdminService
from backend.application.services.shared_ride_analytics_service import SharedRideAnalyticsService
from backend.application.services.admin_governance_service import AdminGovernanceService

router = APIRouter(prefix="/admin", tags=["Platform Administration"])

async def get_admin_actor(
    user: User = Depends(get_current_admin)
) -> User:
    """
    Resolves the administrator actor for controls center actions.
    Enforces strict JWT authentication, active session verification, and administrator RBAC.
    """
    return user


@router.get("/live-feed")
async def get_live_mobility_feed(
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    """Return operational data sourced only from persisted records.

    Missing telemetry, assignments, payment details, and profile attributes remain
    unavailable rather than being replaced with synthetic values.
    """
    safe_limit = max(1, min(500, limit if isinstance(limit, int) else 200))
    active_statuses = ACTIVE_RIDE_STATUSES

    total_users_count = (await db.execute(select(func.count(User.id)))).scalar_one()
    total_customers_count = (await db.execute(
        select(func.count(User.id)).where(User.role == "customer")
    )).scalar_one()
    total_drivers_count = (await db.execute(
        select(func.count(User.id)).where(User.role == "driver")
    )).scalar_one()

    pending_kyc_count = (await db.execute(
        select(func.count(DriverProfile.id)).where(
            or_(
                DriverProfile.approval_status == "PENDING",
                DriverProfile.approval_status == "pending",
                DriverProfile.approval_status.is_(None)
            )
        )
    )).scalar_one()

    active_rides_count = (await db.execute(
        select(func.count(Ride.id)).where(Ride.status.in_(active_statuses))
    )).scalar_one()
    waiting_riders_count = (await db.execute(
        select(func.count(Ride.id)).where(Ride.status == "REQUESTED")
    )).scalar_one()

    gross_booking_cents = (await db.execute(
        select(func.coalesce(func.sum(Ride.final_fare_cents), 0)).where(
            Ride.status == "COMPLETED",
            Ride.final_fare_cents.is_not(None)
        )
    )).scalar_one()
    gross_booking_inr = round(gross_booking_cents / 100.0, 2)

    now = datetime.now(timezone.utc)
    heartbeat_cutoff = now - timedelta(minutes=15)
    online_drivers_count = (await db.execute(
        select(func.count(DriverAvailability.id))
        .join(DriverProfile, DriverAvailability.driver_id == DriverProfile.id)
        .where(
            DriverAvailability.is_online.is_(True),
            DriverAvailability.last_heartbeat >= heartbeat_cutoff,
            func.upper(DriverProfile.approval_status).in_(["APPROVED", "YES", "TRUE", "1"])
        )
    )).scalar_one()

    driver_rows = (await db.execute(
        select(DriverProfile, User)
        .join(User, DriverProfile.user_id == User.id)
        .order_by(DriverProfile.created_at.desc())
        .limit(safe_limit)
    )).all()
    driver_ids = [profile.id for profile, _ in driver_rows]
    if driver_ids:
        availability_rows = (await db.execute(
            select(DriverAvailability).where(DriverAvailability.driver_id.in_(driver_ids))
        )).scalars().all()
    else:
        availability_rows = []
    availability_by_driver = {item.driver_id: item for item in availability_rows}

    # Fetch only the newest persisted GPS point per bounded driver; do not load full location history.
    if driver_ids:
        latest_location_ids = (
            select(
                DriverLocation.id.label("location_id"),
                func.row_number().over(
                    partition_by=DriverLocation.driver_id,
                    order_by=(DriverLocation.recorded_at.desc(), DriverLocation.id.desc())
                ).label("row_number")
            )
            .where(DriverLocation.driver_id.in_(driver_ids))
            .subquery()
        )
        location_rows = (await db.execute(
            select(DriverLocation)
            .join(latest_location_ids, DriverLocation.id == latest_location_ids.c.location_id)
            .where(latest_location_ids.c.row_number == 1)
        )).scalars().all()
    else:
        location_rows = []
    locations_by_driver = {location.driver_id: location for location in location_rows}

    if driver_ids:
        assignment_rows = (await db.execute(
            select(DriverVehicleAssignment, Vehicle, VehicleCategory)
            .join(Vehicle, DriverVehicleAssignment.vehicle_id == Vehicle.id)
            .join(VehicleCategory, Vehicle.category_id == VehicleCategory.id)
            .where(
                DriverVehicleAssignment.driver_id.in_(driver_ids),
                DriverVehicleAssignment.is_active.is_(True),
                Vehicle.is_active.is_(True)
            )
            .order_by(DriverVehicleAssignment.assigned_at.desc())
        )).all()
    else:
        assignment_rows = []
    vehicle_by_driver = {}
    for assignment, vehicle, category in assignment_rows:
        vehicle_by_driver.setdefault(assignment.driver_id, (vehicle, category))

    # Registration visibility is separate from operational assignment. Pending
    # vehicles must be visible to Admin without becoming dispatch-eligible.
    if driver_ids:
        registered_assignment_rows = (await db.execute(
            select(DriverVehicleAssignment, Vehicle, VehicleCategory)
            .join(Vehicle, DriverVehicleAssignment.vehicle_id == Vehicle.id)
            .join(VehicleCategory, Vehicle.category_id == VehicleCategory.id)
            .where(DriverVehicleAssignment.driver_id.in_(driver_ids))
            .order_by(DriverVehicleAssignment.assigned_at.desc())
        )).all()
    else:
        registered_assignment_rows = []
    registered_vehicle_by_driver = {}
    for assignment, vehicle, category in registered_assignment_rows:
        registered_vehicle_by_driver.setdefault(assignment.driver_id, (assignment, vehicle, category))

    formatted_drivers = []
    drivers_by_id = {}
    for profile, user in driver_rows:
        approval = str(profile.approval_status or "PENDING").strip().upper()
        if approval in {"APPROVED", "YES", "TRUE", "1"}:
            canonical_approval = "APPROVED"
        elif approval in {"REJECTED", "REJECT", "NO"}:
            canonical_approval = "REJECTED"
        elif approval == "SUSPENDED":
            canonical_approval = "SUSPENDED"
        else:
            canonical_approval = "PENDING"

        availability = availability_by_driver.get(profile.id)
        heartbeat = availability.last_heartbeat if availability else None
        if heartbeat and heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=timezone.utc)
        is_fresh_online = bool(
            availability
            and availability.is_online
            and heartbeat
            and heartbeat >= heartbeat_cutoff
        )
        if canonical_approval != "APPROVED":
            driver_status = canonical_approval
        elif is_fresh_online and availability.is_busy:
            driver_status = "IN_TRIP"
        elif is_fresh_online:
            driver_status = "AVAILABLE"
        else:
            driver_status = "OFFLINE"

        location = locations_by_driver.get(profile.id)
        active_vehicle_data = vehicle_by_driver.get(profile.id)
        registered_vehicle_data = registered_vehicle_by_driver.get(profile.id)
        if active_vehicle_data:
            vehicle, category = active_vehicle_data
            vehicle_assignment_status = "ACTIVE"
        elif registered_vehicle_data:
            _assignment, vehicle, category = registered_vehicle_data
            vehicle_assignment_status = "PENDING_ACTIVATION"
        else:
            vehicle, category = (None, None)
            vehicle_assignment_status = "NOT_REGISTERED"
        driver_data = {
            "id": str(profile.id),
            "user_id": str(user.id),
            "name": user.full_name or "Name unavailable",
            "phone": user.phone_number or "",
            "plate": vehicle.license_plate if vehicle else "",
            "model": " ".join(part for part in [vehicle.make, vehicle.model] if part) if vehicle else "",
            "category": category.name if category else "",
            "vehicle_assignment_status": vehicle_assignment_status,
            "vehicle_is_active": bool(vehicle.is_active) if vehicle else False,
            "status": driver_status,
            "approval_status": canonical_approval,
            "lat": float(location.latitude) if location else None,
            "lng": float(location.longitude) if location else None,
            "location_recorded_at": location.recorded_at.isoformat() if location else None,
            "location_is_stale": bool(location and (
                (location.recorded_at.replace(tzinfo=timezone.utc) if location.recorded_at.tzinfo is None else location.recorded_at) < heartbeat_cutoff
            )),
            "battery": None,
            "speed": round(float(location.speed) * 3.6, 1) if location and location.speed is not None else None,
            "rating": float(profile.rating_average) if profile.rating_count else None,
            "trips": int(profile.total_trips or 0),
            "dl": profile.license_number or ""
        }
        formatted_drivers.append(driver_data)
        drivers_by_id[str(profile.id)] = driver_data

    customer_rows = (await db.execute(
        select(User, CustomerProfile)
        .outerjoin(CustomerProfile, CustomerProfile.user_id == User.id)
        .where(User.role == "customer")
        .order_by(User.created_at.desc())
        .limit(safe_limit)
    )).all()
    customer_profile_ids = [profile.id for _, profile in customer_rows if profile]
    if customer_profile_ids:
        customer_stats_rows = (await db.execute(
            select(
                Ride.customer_id,
                func.count(Ride.id).label("completed_ride_count"),
                func.coalesce(func.sum(Ride.final_fare_cents), 0).label("completed_spend_cents")
            )
            .where(
                Ride.status == "COMPLETED",
                Ride.customer_id.in_(customer_profile_ids),
            )
            .group_by(Ride.customer_id)
        )).all()
    else:
        customer_stats_rows = []
    customer_stats = {
        row.customer_id: {
            "rides": int(row.completed_ride_count or 0),
            "spend_cents": int(row.completed_spend_cents or 0)
        }
        for row in customer_stats_rows
    }

    customers_by_profile_id = {}
    formatted_customers = []
    for user, profile in customer_rows:
        stats = customer_stats.get(profile.id, {"rides": 0, "spend_cents": 0}) if profile else {"rides": 0, "spend_cents": 0}
        customer_data = {
            "id": str(user.id),
            "profile_id": str(profile.id) if profile else None,
            "name": user.full_name or "Name unavailable",
            "phone": user.phone_number or "",
            "email": user.email or "",
            "rides": stats["rides"],
            "spend": f"₹{stats['spend_cents'] / 100.0:,.2f}",
            "rating": float(profile.rating_average) if profile and profile.rating_count else None,
            "active": bool(user.is_active)
        }
        formatted_customers.append(customer_data)
        if profile:
            customers_by_profile_id[profile.id] = customer_data

    active_ride_rows = (await db.execute(
        select(Ride)
        .where(Ride.status.in_(active_statuses))
        .order_by(Ride.requested_at.desc())
        .limit(min(safe_limit, 100))
    )).scalars().all()
    active_ride_ids = [ride.id for ride in active_ride_rows]
    dispatch_assignment_rows = []
    if active_ride_ids:
        dispatch_assignment_rows = (await db.execute(
            select(RideAssignment)
            .where(RideAssignment.ride_id.in_(active_ride_ids))
            .order_by(RideAssignment.offered_at.desc())
        )).scalars().all()
    latest_dispatch_by_ride = {}
    for assignment in dispatch_assignment_rows:
        latest_dispatch_by_ride.setdefault(assignment.ride_id, assignment)

    vehicle_ids = {ride.vehicle_id for ride in active_ride_rows if ride.vehicle_id}
    vehicles_by_id = {}
    if vehicle_ids:
        vehicle_rows = (await db.execute(
            select(Vehicle).where(Vehicle.id.in_(vehicle_ids))
        )).scalars().all()
        vehicles_by_id = {vehicle.id: vehicle for vehicle in vehicle_rows}

    formatted_rides = []
    formatted_riders = []
    for ride in active_ride_rows:
        customer = customers_by_profile_id.get(ride.customer_id)
        driver = drivers_by_id.get(str(ride.assigned_driver_id)) if ride.assigned_driver_id else None
        vehicle = vehicles_by_id.get(ride.vehicle_id) if ride.vehicle_id else None
        if not vehicle and ride.assigned_driver_id:
            assigned = vehicle_by_driver.get(str(ride.assigned_driver_id))
            vehicle = assigned[0] if assigned else None

        fare_cents = ride.final_fare_cents
        if fare_cents is None:
            fare_cents = ride.estimated_fare_cents
        fare_label = f"₹{fare_cents / 100.0:.2f}" if fare_cents is not None else "Not available"
        latest_dispatch = latest_dispatch_by_ride.get(ride.id)
        expires_at = latest_dispatch.expires_at if latest_dispatch else None
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        offer_is_live = bool(
            latest_dispatch
            and latest_dispatch.status == "OFFERED"
            and ride.status == "REQUESTED"
            and ride.assigned_driver_id is None
            and expires_at
            and expires_at > now
        )
        current_offer = {
            "assignment_id": latest_dispatch.id,
            "driver_id": latest_dispatch.driver_id,
            "status": latest_dispatch.status,
            "expires_at": expires_at.isoformat(),
            "expires_in_seconds": max(0, int((expires_at - now).total_seconds())),
        } if offer_is_live else None
        formatted_rides.append({
            "id": str(ride.id),
            "rider": customer["name"] if customer else "Customer unavailable",
            "driver": driver["name"] if driver else "Unassigned",
            "plate": vehicle.license_plate if vehicle else "",
            "pickup": ride.pickup_address,
            "drop": ride.destination_address,
            "fare": fare_label,
            "payment": ride.payment_method or "Not recorded",
            "status": ride.status or "UNKNOWN",
            "dispatch_status": "OFFERED" if offer_is_live else ("SEARCHING" if ride.status == "REQUESTED" else None),
            "current_offer": current_offer,
            "latest_assignment": {
                "assignment_id": latest_dispatch.id,
                "driver_id": latest_dispatch.driver_id,
                "status": latest_dispatch.status,
                "expires_at": expires_at.isoformat() if expires_at else None,
            } if latest_dispatch else None
        })

        if ride.status == "REQUESTED":
            requested_at = ride.requested_at
            if requested_at and requested_at.tzinfo is None:
                requested_at = requested_at.replace(tzinfo=timezone.utc)
            wait_minutes = max(0.0, (now - requested_at).total_seconds() / 60.0) if requested_at else None
            formatted_riders.append({
                "id": str(ride.id),
                "ride_id": str(ride.id),
                "name": customer["name"] if customer else "Customer unavailable",
                "phone": customer["phone"] if customer else "",
                "lat": float(ride.pickup_latitude),
                "lng": float(ride.pickup_longitude),
                "status": "WAITING",
                "pickup": ride.pickup_address,
                "targetDrop": ride.destination_address,
                "waitMins": round(wait_minutes, 1) if wait_minutes is not None else None,
                "fare": fare_label,
                "payment": ride.payment_method or "Not recorded",
                "rating": None,
                "trips": customer["rides"] if customer else 0
            })

    categories = (await db.execute(
        select(VehicleCategory).order_by(VehicleCategory.sort_order.asc())
    )).scalars().all()
    fare_rows = (await db.execute(
        select(FareRule)
        .where(
            FareRule.is_active.is_(True),
            FareRule.workflow_status.in_(["ACTIVE", "APPROVED"]),
            FareRule.effective_from <= now,
            or_(FareRule.effective_until.is_(None), FareRule.effective_until > now)
        )
        .order_by(FareRule.city_code.asc(), FareRule.effective_from.desc(), FareRule.version.desc())
    )).scalars().all()
    icons_by_code = {
        "E_RICKSHAW_STANDARD": "🛺",
        "E_RICKSHAW_SHARE": "👥",
        "E_AUTO": "⚡",
        "E_CARGO_LOADER": "📦",
        "BIKE": "🛵"
    }
    category_by_id = {category.id: category for category in categories}
    formatted_tariffs = []
    for rule in fare_rows:
        category = category_by_id.get(rule.category_id)
        if not category:
            continue
        base_fare = rule.base_fare_cents / 100.0
        per_km = rule.per_km_cents / 100.0
        per_minute = rule.per_minute_cents / 100.0
        minimum_fare = rule.minimum_fare_cents / 100.0
        formatted_tariffs.append({
            "id": category.id,
            "ruleId": rule.id,
            "cityCode": rule.city_code,
            "code": category.code,
            "name": category.name,
            "desc": category.description or "",
            "base": f"₹{base_fare:.0f}",
            "perKm": f"₹{per_km:.1f}/km",
            "perMin": f"₹{per_minute:.1f}/min",
            "minFare": f"₹{minimum_fare:.0f}",
            "baseFareRupees": base_fare,
            "perKmRupees": per_km,
            "perMinuteRupees": per_minute,
            "minimumFareRupees": minimum_fare,
            "surgeMultiplier": rule.surge_multiplier,
            "icon": icons_by_code.get(category.code, "🛺"),
            "iconUrl": category.icon_url,
            "capacity": category.capacity,
            "isElectric": getattr(category, "is_electric", True),
            "active": bool(category.is_active)
        })

    formatted_categories = [
        {
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "description": c.description or "",
            "capacity": c.capacity,
            "sort_order": c.sort_order,
            "is_active": bool(c.is_active),
            "is_electric": bool(getattr(c, "is_electric", True)),
            "icon_url": c.icon_url or "",
            "icon": icons_by_code.get(c.code, "🛺"),
        }
        for c in categories
    ]

    return {
        "stats": {
            "online_drivers": int(online_drivers_count or 0),
            "active_rides": int(active_rides_count or 0),
            "waiting_riders": int(waiting_riders_count or 0),
            "gross_booking_inr": gross_booking_inr,
            "pending_kyc": int(pending_kyc_count or 0),
            "total_customers": int(total_customers_count or 0),
            "total_drivers": int(total_drivers_count or 0),
            "total_users": int(total_users_count or 0),
            "platform_status": "OPERATIONAL"
        },
        "drivers": formatted_drivers,
        "riders": formatted_riders,
        "active_rides": formatted_rides,
        "customers": formatted_customers,
        "tariffs": formatted_tariffs,
        "vehicle_categories": formatted_categories
    }

@router.get("/shared-rides/analytics")
async def get_shared_ride_operational_analytics(
    days: int = Query(30, ge=1, le=365),
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db),
):
    return await SharedRideAnalyticsService(db).get_operational_analytics(days)


# India operating-city directory. A directory entry is geographic master data only:
# booking eligibility is independently gated by an active service-area polygon and
# active city/category fare rules.
INDIA_ADMIN_REGIONS = {
    "AP": ("Andhra Pradesh", "STATE"), "AR": ("Arunachal Pradesh", "STATE"),
    "AS": ("Assam", "STATE"), "BR": ("Bihar", "STATE"),
    "CG": ("Chhattisgarh", "STATE"), "GA": ("Goa", "STATE"),
    "GJ": ("Gujarat", "STATE"), "HR": ("Haryana", "STATE"),
    "HP": ("Himachal Pradesh", "STATE"), "JH": ("Jharkhand", "STATE"),
    "KA": ("Karnataka", "STATE"), "KL": ("Kerala", "STATE"),
    "MP": ("Madhya Pradesh", "STATE"), "MH": ("Maharashtra", "STATE"),
    "MN": ("Manipur", "STATE"), "ML": ("Meghalaya", "STATE"),
    "MZ": ("Mizoram", "STATE"), "NL": ("Nagaland", "STATE"),
    "OD": ("Odisha", "STATE"), "PB": ("Punjab", "STATE"),
    "RJ": ("Rajasthan", "STATE"), "SK": ("Sikkim", "STATE"),
    "TN": ("Tamil Nadu", "STATE"), "TS": ("Telangana", "STATE"),
    "TR": ("Tripura", "STATE"), "UP": ("Uttar Pradesh", "STATE"),
    "UK": ("Uttarakhand", "STATE"), "WB": ("West Bengal", "STATE"),
    "AN": ("Andaman and Nicobar Islands", "UNION_TERRITORY"),
    "CH": ("Chandigarh", "UNION_TERRITORY"),
    "DH": ("Dadra and Nagar Haveli and Daman and Diu", "UNION_TERRITORY"),
    "DL": ("Delhi", "UNION_TERRITORY"),
    "JK": ("Jammu and Kashmir", "UNION_TERRITORY"),
    "LA": ("Ladakh", "UNION_TERRITORY"),
    "LD": ("Lakshadweep", "UNION_TERRITORY"),
    "PY": ("Puducherry", "UNION_TERRITORY"),
}


class OperatingCityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city_code: str = Field(..., min_length=2, max_length=32)
    city_name: str = Field(..., min_length=2, max_length=128)
    state_code: str = Field(..., min_length=2, max_length=8)
    district_code: Optional[str] = Field(None, min_length=2, max_length=32)
    district_name: Optional[str] = Field(None, min_length=2, max_length=128)
    timezone: str = Field(default="Asia/Kolkata", min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_directory_values(self):
        import re
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        self.city_code = self.city_code.strip().upper()
        self.city_name = self.city_name.strip()
        if len(self.city_name) < 2:
            raise ValueError("city_name must contain at least 2 non-whitespace characters.")
        self.state_code = self.state_code.strip().upper()
        self.timezone = self.timezone.strip()
        if self.district_code is not None:
            self.district_code = self.district_code.strip().upper()
        if self.district_name is not None:
            self.district_name = self.district_name.strip()
        if bool(self.district_code) != bool(self.district_name):
            raise ValueError("district_code and district_name must be supplied together.")
        if self.district_code and not re.fullmatch(r"[A-Z0-9_]{2,32}", self.district_code):
            raise ValueError("district_code must contain only A-Z, 0-9, and underscores.")
        if not re.fullmatch(r"[A-Z0-9_]{2,32}", self.city_code):
            raise ValueError("city_code must contain only A-Z, 0-9, and underscores.")
        if self.state_code not in INDIA_ADMIN_REGIONS:
            raise ValueError("state_code must be one of India's 28 states or 8 union territories.")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("timezone must be a valid IANA time-zone identifier.")
        return self


class OperatingCityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city_name: Optional[str] = Field(None, min_length=2, max_length=128)
    district_code: Optional[str] = Field(None, min_length=2, max_length=32)
    district_name: Optional[str] = Field(None, min_length=2, max_length=128)
    state_code: Optional[str] = Field(None, min_length=2, max_length=8)
    timezone: Optional[str] = Field(None, min_length=1, max_length=64)
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def validate_update_values(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        if not self.model_fields_set:
            raise ValueError("At least one field must be supplied.")
        if ("district_code" in self.model_fields_set) != ("district_name" in self.model_fields_set):
            raise ValueError("district_code and district_name must be updated together.")
        if self.district_code is not None:
            import re
            self.district_code = self.district_code.strip().upper()
            if not re.fullmatch(r"[A-Z0-9_]{2,32}", self.district_code):
                raise ValueError("district_code must contain only A-Z, 0-9, and underscores.")
        if self.district_name is not None:
            self.district_name = self.district_name.strip()
            if len(self.district_name) < 2:
                raise ValueError("district_name must contain at least 2 non-whitespace characters.")
        if self.city_name is not None:
            self.city_name = self.city_name.strip()
            if len(self.city_name) < 2:
                raise ValueError("city_name must contain at least 2 non-whitespace characters.")
        if self.state_code is not None:
            self.state_code = self.state_code.strip().upper()
            if self.state_code not in INDIA_ADMIN_REGIONS:
                raise ValueError("state_code must be one of India's 28 states or 8 union territories.")
        if self.timezone is not None:
            self.timezone = self.timezone.strip()
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError("timezone must be a valid IANA time-zone identifier.")
        return self


def _operating_city_payload(
    city,
    service_area_count: int,
    active_fare_count: int,
    active_category_count: int,
    invalid_service_area_count: int = 0,
    total_active_category_count: int = 0,
):
    region = INDIA_ADMIN_REGIONS.get((city.state_code or "").upper())
    not_ready_reasons: List[str] = []
    if not city.is_active:
        not_ready_reasons.append("City directory entry is inactive")
    if service_area_count <= 0:
        if invalid_service_area_count > 0:
            not_ready_reasons.append("Active service-area polygon has invalid coordinates or inconsistent approval lifecycle")
        else:
            not_ready_reasons.append("No active SERVICE_AREA polygon configured")
    if total_active_category_count <= 0:
        not_ready_reasons.append("No active vehicle categories configured")
    elif active_fare_count <= 0 or active_category_count <= 0:
        not_ready_reasons.append("No applicable active fare rules for active vehicle categories")
    elif active_category_count < total_active_category_count:
        missing_count = total_active_category_count - active_category_count
        not_ready_reasons.append(
            f"Missing applicable active fare rules for {missing_count} of {total_active_category_count} active vehicle categories"
        )
    booking_ready = bool(
        city.is_active
        and service_area_count > 0
        and total_active_category_count > 0
        and active_fare_count > 0
        and active_category_count >= total_active_category_count
        and len(not_ready_reasons) == 0
    )
    return {
        "id": city.id,
        "city_code": city.city_code,
        "city_name": city.city_name,
        "district_code": city.district_code,
        "district_name": city.district_name,
        "state_code": city.state_code,
        "state_name": region[0] if region else None,
        "region_type": region[1] if region else None,
        "country": city.country or "IND",
        "timezone": city.timezone,
        "catalog_active": bool(city.is_active),
        "active_service_area_count": service_area_count,
        "invalid_service_area_count": invalid_service_area_count,
        "active_fare_rule_count": active_fare_count,
        "active_vehicle_category_count": active_category_count,
        "total_active_vehicle_category_count": total_active_category_count,
        "booking_ready": booking_ready,
        "not_ready_reasons": not_ready_reasons,
    }


async def _build_operating_city_metrics(db: AsyncSession, city_codes: List[str]):
    now = datetime.now(timezone.utc)
    normalized_codes = sorted({code.strip().upper() for code in city_codes if code and code.strip()})
    total_active_categories = int((await db.execute(
        select(func.count(VehicleCategory.id)).where(VehicleCategory.is_active.is_(True))
    )).scalar_one())
    valid_service_counts: Dict[str, int] = {}
    invalid_service_counts: Dict[str, int] = {}
    fare_counts: Dict[str, int] = {}
    category_counts: Dict[str, int] = {}
    if normalized_codes:
        # Reuse the process-cached validated spatial index on healthy
        # production data. Booking still fails closed if the index detects an
        # invalid lifecycle, geometry or overlap. Admin readiness must instead
        # explain the affected city as NOT READY, not fail the whole directory.
        from backend.application.services.route_area_index import get_route_area_index
        try:
            area_index = await get_route_area_index(db)
            for area in area_index.active:
                code = area.city_code.strip().upper()
                if code in normalized_codes:
                    valid_service_counts[code] = valid_service_counts.get(code, 0) + 1
        except HTTPException as index_error:
            if index_error.status_code != 503:
                raise
            from shapely.strtree import STRtree
            from backend.application.services.geofence_geometry import parse_stored_geometry
            zone_rows = await db.stream(
                select(
                    GeofenceZone.id,
                    GeofenceZone.name,
                    GeofenceZone.city_code,
                    GeofenceZone.workflow_status,
                    GeofenceZone.coordinates_json,
                ).where(
                    func.upper(GeofenceZone.city_code).in_(normalized_codes),
                    GeofenceZone.zone_type == "SERVICE_AREA",
                    GeofenceZone.is_active.is_(True),
                )
            )
            parsed_areas = []
            invalid_codes: Dict[str, int] = {}
            async for zone in zone_rows:
                code = (zone.city_code or "").strip().upper()
                if str(zone.workflow_status or "").strip().upper() != "ACTIVE":
                    invalid_codes[code] = invalid_codes.get(code, 0) + 1
                    continue
                try:
                    geometry = parse_stored_geometry(zone.coordinates_json)
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    invalid_codes[code] = invalid_codes.get(code, 0) + 1
                    continue
                parsed_areas.append((zone.id, code, geometry))

            # Attribute positive-area overlaps to both affected cities so
            # Admin can show a precise NOT READY status while booking remains
            # globally fail-closed until the topology is reconciled.
            overlapping_ids = set()
            if parsed_areas:
                geometries = [item[2] for item in parsed_areas]
                tree = STRtree(geometries)
                for index, geometry in enumerate(geometries):
                    for raw_other in tree.query(geometry, predicate="intersects"):
                        other = int(raw_other)
                        if other <= index:
                            continue
                        if geometry.intersection(geometries[other]).area > 1e-12:
                            overlapping_ids.update((index, other))
            for index, (_zone_id, code, _geometry) in enumerate(parsed_areas):
                if index in overlapping_ids:
                    invalid_codes[code] = invalid_codes.get(code, 0) + 1
                else:
                    valid_service_counts[code] = valid_service_counts.get(code, 0) + 1
            invalid_service_counts.update({
                code: invalid_service_counts.get(code, 0) + count
                for code, count in invalid_codes.items()
            })
        directory = (
            select(
                func.upper(MultiCityOperatingConfig.city_code).label("city_code"),
                func.upper(MultiCityOperatingConfig.district_code).label("district_code"),
            )
            .where(func.upper(MultiCityOperatingConfig.city_code).in_(normalized_codes))
            .subquery()
        )
        service_area_city_match = (
            select(GeofenceZone.id)
            .where(
                GeofenceZone.id == FareRule.service_area_id,
                GeofenceZone.zone_type == "SERVICE_AREA",
                func.upper(GeofenceZone.city_code) == directory.c.city_code,
            )
            .exists()
        )
        tariff_scope = or_(
            and_(
                FareRule.service_area_id.is_(None),
                func.upper(FareRule.city_code) == directory.c.city_code,
            ),
            and_(
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                directory.c.district_code.is_not(None),
                func.upper(FareRule.district_code) == directory.c.district_code,
            ),
            and_(
                FareRule.service_area_id.is_not(None),
                service_area_city_match,
            ),
        )
        fare_rows = (await db.execute(
            select(directory.c.city_code, func.count(FareRule.id))
            .select_from(directory)
            .join(FareRule, tariff_scope)
            .join(VehicleCategory, VehicleCategory.id == FareRule.category_id)
            .where(
                FareRule.is_active.is_(True),
                FareRule.workflow_status.in_(["ACTIVE", "APPROVED"]),
                FareRule.effective_from <= now,
                or_(FareRule.effective_until.is_(None), FareRule.effective_until > now),
                VehicleCategory.is_active.is_(True),
            ).group_by(directory.c.city_code)
        )).all()
        fare_counts = {str(code): int(count) for code, count in fare_rows if code}
        category_rows = (await db.execute(
            select(directory.c.city_code, func.count(func.distinct(FareRule.category_id)))
            .select_from(directory)
            .join(FareRule, tariff_scope)
            .join(VehicleCategory, VehicleCategory.id == FareRule.category_id)
            .where(
                FareRule.is_active.is_(True),
                FareRule.workflow_status.in_(["ACTIVE", "APPROVED"]),
                FareRule.effective_from <= now,
                or_(FareRule.effective_until.is_(None), FareRule.effective_until > now),
                VehicleCategory.is_active.is_(True),
            ).group_by(directory.c.city_code)
        )).all()
        category_counts = {str(code): int(count) for code, count in category_rows if code}
    return total_active_categories, valid_service_counts, invalid_service_counts, fare_counts, category_counts


@router.get("/operating-cities")
async def list_operating_cities(
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db),
):
    cities = (await db.execute(
        select(MultiCityOperatingConfig).order_by(
            MultiCityOperatingConfig.country.asc(),
            MultiCityOperatingConfig.state_code.asc(),
            MultiCityOperatingConfig.city_name.asc(),
        )
    )).scalars().all()
    city_codes = [city.city_code for city in cities if city.city_code]
    total_active_categories, service_counts, invalid_counts, fare_counts, category_counts = (
        await _build_operating_city_metrics(db, city_codes)
    )
    items = [
        _operating_city_payload(
            city,
            service_counts.get((city.city_code or "").strip().upper(), 0),
            fare_counts.get((city.city_code or "").strip().upper(), 0),
            category_counts.get((city.city_code or "").strip().upper(), 0),
            invalid_service_area_count=invalid_counts.get((city.city_code or "").strip().upper(), 0),
            total_active_category_count=total_active_categories,
        )
        for city in cities
    ]
    return {
        "country": "IND",
        "supported_regions": [
            {"state_code": code, "state_name": name, "region_type": kind}
            for code, (name, kind) in sorted(INDIA_ADMIN_REGIONS.items())
        ],
        "cities": items,
        "count": len(items),
    }


@router.post("/operating-cities", status_code=status.HTTP_201_CREATED)
async def create_operating_city(
    payload: OperatingCityCreate,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db),
):
    duplicate = (await db.execute(
        select(MultiCityOperatingConfig).where(
            func.upper(MultiCityOperatingConfig.city_code) == payload.city_code
        ).limit(1)
    )).scalar_one_or_none()
    if duplicate:
        raise HTTPException(status_code=409, detail="An operating-city directory entry already uses this city_code.")
    city = MultiCityOperatingConfig(
        city_code=payload.city_code,
        city_name=payload.city_name,
        district_code=payload.district_code,
        district_name=payload.district_name,
        state_code=payload.state_code,
        country="IND",
        timezone=payload.timezone,
        # Legacy production schemas still enforce NOT NULL on these
        # compatibility columns. Runtime tax and minimum tariffs are managed
        # by FareRule; keep directory-only registrations non-bookable.
        tax_rate_percentage=0.0,
        min_fare_cents=3000,
        is_active=True,
    )
    db.add(city)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="An operating-city directory entry already uses this city_code.")
    db.add(AuditLog(
        actor_id=admin.id,
        actor_role="admin",
        action="OPERATING_CITY_CREATED",
        target_resource="multi_city_operating_configs",
        target_id=city.id,
        status="SUCCESS",
        metadata_json=json.dumps({
            "city_code": city.city_code,
            "state_code": city.state_code,
            "country": "IND",
            "booking_enabled": False,
        }),
    ))
    await db.commit()
    total_active_categories = int((await db.execute(
        select(func.count(VehicleCategory.id)).where(VehicleCategory.is_active.is_(True))
    )).scalar_one())
    return _operating_city_payload(city, 0, 0, 0, invalid_service_area_count=0, total_active_category_count=total_active_categories)


@router.patch("/operating-cities/{city_id}")
async def update_operating_city(
    city_id: str,
    payload: OperatingCityUpdate,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db),
):
    city = await db.get(MultiCityOperatingConfig, city_id)
    if not city:
        raise HTTPException(status_code=404, detail="Operating-city directory entry not found.")
    changes = payload.model_dump(exclude_unset=True)
    normalized_city_code = (city.city_code or "").strip().upper()
    if changes.get("is_active") is False:
        now = datetime.now(timezone.utc)
        active_service_areas = int((await db.execute(
            select(func.count(GeofenceZone.id)).where(
                func.upper(GeofenceZone.city_code) == normalized_city_code,
                GeofenceZone.zone_type == "SERVICE_AREA",
                GeofenceZone.is_active.is_(True),
            )
        )).scalar_one())
        active_fares = int((await db.execute(
            select(func.count(FareRule.id)).where(
                func.upper(FareRule.city_code) == normalized_city_code,
                FareRule.is_active.is_(True),
                FareRule.workflow_status.in_(["ACTIVE", "APPROVED"]),
                or_(FareRule.effective_until.is_(None), FareRule.effective_until > now),
            )
        )).scalar_one())
        if active_service_areas or active_fares:
            raise HTTPException(
                status_code=409,
                detail="Deactivate this city's active service-area polygons and fare rules before deactivating its directory entry.",
            )
    if "district_code" in changes and changes["district_code"] != city.district_code:
        now = datetime.now(timezone.utc)
        live_zone = (await db.execute(
            select(func.count(GeofenceZone.id)).where(
                func.upper(GeofenceZone.city_code) == normalized_city_code,
                GeofenceZone.zone_type == "SERVICE_AREA",
                GeofenceZone.is_active.is_(True),
            )
        )).scalar_one()
        live_city_rule = (await db.execute(
            select(func.count(FareRule.id)).where(
                func.upper(FareRule.city_code) == normalized_city_code,
                FareRule.is_active.is_(True),
                FareRule.workflow_status.in_(["ACTIVE", "APPROVED"]),
                or_(FareRule.effective_until.is_(None), FareRule.effective_until > now),
            )
        )).scalar_one()
        if live_zone or live_city_rule:
            raise HTTPException(
                status_code=409,
                detail="District mapping cannot change while this city has active service-area polygons or active city fare rules.",
            )
    before = {key: getattr(city, key) for key in changes}
    for key, value in changes.items():
        setattr(city, key, value)
    db.add(AuditLog(
        actor_id=admin.id,
        actor_role="admin",
        action="OPERATING_CITY_UPDATED",
        target_resource="multi_city_operating_configs",
        target_id=city.id,
        status="SUCCESS",
        metadata_json=json.dumps({"before": before, "after": changes}, ensure_ascii=False),
    ))
    await db.commit()
    total_active_categories, service_counts, invalid_counts, fare_counts, category_counts = (
        await _build_operating_city_metrics(db, [city.city_code] if city.city_code else [])
    )
    return _operating_city_payload(
        city,
        service_counts.get(normalized_city_code, 0),
        fare_counts.get(normalized_city_code, 0),
        category_counts.get(normalized_city_code, 0),
        invalid_service_area_count=invalid_counts.get(normalized_city_code, 0),
        total_active_category_count=total_active_categories,
    )


class UserStatusUpdate(BaseModel):
    is_active: bool
    reason: str = Field(min_length=10, max_length=1000)

class DriverApprovalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_status: Optional[str] = Field(None, json_schema_extra={"example": "APPROVED"})  # APPROVED, REJECTED, SUSPENDED
    status: Optional[str] = None
    rejection_reason: Optional[str] = None

    @model_validator(mode="after")
    def validate_statuses(self) -> "DriverApprovalUpdate":
        norm_approval = self.approval_status.strip().upper() if self.approval_status and self.approval_status.strip() else None
        norm_status = self.status.strip().upper() if self.status and self.status.strip() else None

        if norm_approval and norm_status and norm_approval != norm_status:
            raise ValueError("Conflicting approval status values provided in payload.")

        effective = norm_approval or norm_status
        if not effective:
            raise ValueError("Approval status is required.")

        VALID_STATUSES = {"APPROVED", "REJECTED", "SUSPENDED"}
        if effective not in VALID_STATUSES:
            raise ValueError(f"Invalid approval status. Must be one of: {', '.join(sorted(VALID_STATUSES))}")

        return self

    @property
    def target_status(self) -> str:
        norm_approval = self.approval_status.strip().upper() if self.approval_status and self.approval_status.strip() else None
        norm_status = self.status.strip().upper() if self.status and self.status.strip() else None
        return norm_approval or norm_status or ""

class DriverDocumentReviewPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verification_status: str = Field(..., json_schema_extra={"example": "VERIFIED"})
    review_notes: Optional[str] = None
    reason: Optional[str] = None
    revocation_justification: Optional[str] = None

class CreateFareRulePayload(BaseModel):
    category_id: str
    service_area_id: Optional[str] = Field(None, min_length=36, max_length=36)
    city_code: Optional[str] = Field(None, min_length=2, max_length=32)
    district_code: Optional[str] = Field(None, min_length=2, max_length=32)
    base_fare_cents: int = Field(..., ge=0)
    per_km_cents: int = Field(..., ge=0)
    per_minute_cents: int = Field(..., ge=0)
    minimum_fare_cents: int = Field(..., ge=0)
    surge_multiplier: float = Field(default=1.0, ge=1.0, le=5.0)
    fare_cap_cents: Optional[int] = Field(default=None, ge=0)
    inter_area_surcharge_cents: int = Field(default=0, ge=0)
    inter_city_surcharge_cents: int = Field(default=0, ge=0)
    inter_state_surcharge_cents: int = Field(default=0, ge=0)
    outside_area_surcharge_cents: int = Field(default=0, ge=0)
    cancellation_fee_cents: int = Field(default=0, ge=0)
    tax_percentage: float = Field(default=0.0, ge=0.0, le=50.0)
    amenities_fee_cents: int = Field(default=0, ge=0)
    grace_waiting_minutes: int = Field(default=5, ge=0, le=120)
    per_minute_waiting_cents: int = Field(default=0, ge=0)
    shared_discount_percentage: float = Field(default=0.0, ge=0.0, le=100.0)

    @model_validator(mode="after")
    def validate_fare_scope(self):
        if self.service_area_id:
            if self.city_code or self.district_code:
                raise ValueError("Service-area tariffs cannot also declare a city or district scope.")
        elif not self.city_code and not self.district_code:
            raise ValueError("Provide a service_area_id, city_code, or district_code for an explicit tariff scope.")
        if self.city_code:
            self.city_code = self.city_code.strip().upper()
        if self.district_code:
            self.district_code = self.district_code.strip().upper()
        return self

class UpdateFareRulePayload(BaseModel):
    city_code: str = Field(..., min_length=2, max_length=32)
    base_fare_rupees: Optional[float] = Field(None, ge=0.0)
    per_km_rupees: Optional[float] = Field(None, ge=0.0)
    per_minute_rupees: Optional[float] = Field(None, ge=0.0)
    minimum_fare_rupees: Optional[float] = Field(None, ge=0.0)
    surge_multiplier: Optional[float] = Field(None, ge=1.0, le=5.0)
    cancellation_fee_rupees: Optional[float] = Field(None, ge=0.0)
    fare_cap_rupees: Optional[float] = Field(None, ge=0.0)
    base_fare_cents: Optional[int] = Field(None, ge=0)
    per_km_cents: Optional[int] = Field(None, ge=0)
    per_minute_cents: Optional[int] = Field(None, ge=0)
    minimum_fare_cents: Optional[int] = Field(None, ge=0)
    inter_area_surcharge_cents: Optional[int] = Field(None, ge=0)
    inter_city_surcharge_cents: Optional[int] = Field(None, ge=0)
    inter_state_surcharge_cents: Optional[int] = Field(None, ge=0)
    outside_area_surcharge_cents: Optional[int] = Field(None, ge=0)
    inter_area_surcharge_rupees: Optional[float] = Field(None, ge=0.0)
    inter_city_surcharge_rupees: Optional[float] = Field(None, ge=0.0)
    inter_state_surcharge_rupees: Optional[float] = Field(None, ge=0.0)
    outside_area_surcharge_rupees: Optional[float] = Field(None, ge=0.0)
    tax_percentage: Optional[float] = Field(None, ge=0.0, le=50.0)
    amenities_fee_rupees: Optional[float] = Field(None, ge=0.0)
    amenities_fee_cents: Optional[int] = Field(None, ge=0)
    grace_waiting_minutes: Optional[int] = Field(None, ge=0, le=120)
    per_minute_waiting_rupees: Optional[float] = Field(None, ge=0.0)
    per_minute_waiting_cents: Optional[int] = Field(None, ge=0)
    shared_discount_percentage: Optional[float] = Field(None, ge=0.0, le=100.0)
    reason: Optional[str] = "Admin runtime tariff adjustment"

class UpdateSurgePayload(BaseModel):
    surge_multiplier: float = Field(..., ge=1.0, le=5.0)
    category_id: Optional[str] = None
    reason: Optional[str] = "Corridor dynamic surge adjustment"

class ApproveFareDraftPayload(BaseModel):
    reason: str = Field(..., min_length=10)

class ActivateFareDraftPayload(BaseModel):
    effective_from: Optional[datetime] = None

@router.get("/dashboard/stats")
async def get_dashboard_stats(admin: User = Depends(get_admin_actor), db: AsyncSession = Depends(get_db)):
    service = AdminService(db)
    return await service.get_dashboard_metrics()

@router.get("/users")
async def list_users(
    role: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    active: Optional[bool] = Query(None),
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    return await AdminGovernanceService(db).list_users(role=role or "", search=search or "", active=active, page=page, limit=limit)

@router.put("/users/{user_id}/status")
async def update_user_status(
    user_id: str,
    payload: UserStatusUpdate,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    service = AdminService(db)
    return await AdminGovernanceService(db).set_customer_status(admin.id, user_id, payload.is_active, payload.reason)

@router.get("/drivers")
async def list_drivers(
    approval_status: Optional[str] = Query(None),
    state_code: Optional[str] = Query(None),
    city: Optional[str] = Query(None),
    locality: Optional[str] = Query(None),
    service_area_id: Optional[str] = Query(None),
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    return await AdminGovernanceService(db).list_drivers(
        approval_status=approval_status or "",
        state_code=state_code or "",
        city=city or "",
        locality=locality or "",
        service_area_id=service_area_id or "",
    )

@router.put("/drivers/{driver_id}/approval")
async def review_driver(
    driver_id: str,
    payload: DriverApprovalUpdate,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    target_status = payload.target_status
    if not target_status:
        raise HTTPException(status_code=422, detail="Approval status is required.")

    from backend.domain.models import DriverProfile, DriverDocument
    from sqlalchemy import select

    driver = await db.get(DriverProfile, driver_id)
    if not driver:
        raise HTTPException(status_code=404, detail="Driver record not found.")

    service = AdminService(db)
    return await service.review_driver_approval(
        admin_id=admin.id,
        driver_id=driver_id,
        status=target_status,
        rejection_reason=payload.rejection_reason
    )

class DriverDutyAdminPayload(BaseModel):
    is_online: bool
    reason: Optional[str] = "Admin operational override"

@router.put("/drivers/{driver_id}/duty")
async def admin_set_driver_duty(
    driver_id: str,
    payload: DriverDutyAdminPayload,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import DriverProfile, AdministrativeAuditLog
    import json
    driver = await db.get(DriverProfile, driver_id)
    if not driver:
        raise HTTPException(status_code=404, detail="Driver record not found.")

    from backend.application.services.driver_service import DriverService
    result = await DriverService(db).toggle_availability(driver.user_id, payload.is_online)

    audit = AdministrativeAuditLog(
        admin_user_id=admin.id,
        action="ADMIN_SET_DRIVER_DUTY",
        target_resource="driver_availability",
        target_id=driver_id,
        changes_json=json.dumps({"is_online": payload.is_online, "reason": payload.reason})
    )
    db.add(audit)
    await db.commit()

    # Notify Admin dashboards only after the authoritative duty change is committed.
    try:
        from backend.api.routes.ws import ws_manager
        await ws_manager.broadcast_admin({
            "event_type": "DRIVER_DUTY_UPDATED",
            "payload": {
                "driver_id": driver.id,
                "user_id": driver.user_id,
                "is_online": result["is_online"],
                "changed_at": result.get("last_heartbeat"),
                "changed_by": admin.id,
            },
        })
    except Exception:
        # The authenticated live-feed polling remains the reconciliation fallback.
        import logging
        logging.getLogger(__name__).warning(
            "Failed to publish Admin driver-duty event for driver %s", driver.id,
            exc_info=True,
        )
    return result

    audit = AdministrativeAuditLog(
        admin_user_id=admin.id,
        action="ADMIN_SET_DRIVER_DUTY",
        target_resource="driver_availability",
        target_id=driver_id,
        changes_json=json.dumps({"is_online": payload.is_online, "reason": payload.reason})
    )
    db.add(audit)
    await db.commit()
    return result

class DriverSafetyEvidenceSubmissionPayload(BaseModel):
    verification_type: Literal["IDENTITY", "BACKGROUND"]
    evidence_document_id: str = Field(..., min_length=1, max_length=36)
    evidence_reference: str = Field(..., min_length=3, max_length=128)
    evidence_issued_at: datetime
    issuing_authority: Optional[str] = Field(default=None, max_length=160)
    expires_at: Optional[datetime] = None
    identity_and_live_person_match: bool = False


class DriverSafetyEvidenceReviewPayload(BaseModel):
    decision: Literal["VERIFY", "REJECT"]
    review_notes: str = Field(..., min_length=10, max_length=2000)


class DriverSafetyEvidenceRevocationPayload(BaseModel):
    reason: str = Field(..., min_length=10, max_length=2000)


@router.get("/drivers/{driver_id}/safety-review")
async def get_driver_safety_review(
    driver_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).get_driver_safety_review(driver_id)


@router.get("/drivers/{driver_id}/safety-verifications")
async def list_driver_safety_verifications(
    driver_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.driver_safety_verification_service import DriverSafetyVerificationService
    return await DriverSafetyVerificationService(db).list_for_driver(driver_id)


@router.post("/drivers/{driver_id}/safety-verifications", status_code=201)
async def submit_driver_safety_verification(
    driver_id: str,
    payload: DriverSafetyEvidenceSubmissionPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.driver_safety_verification_service import DriverSafetyVerificationService
    return await DriverSafetyVerificationService(db).submit(
        driver_id=driver_id,
        admin_id=admin.id,
        verification_type=payload.verification_type,
        evidence_document_id=payload.evidence_document_id,
        evidence_reference=payload.evidence_reference,
        evidence_issued_at=payload.evidence_issued_at,
        issuing_authority=payload.issuing_authority,
        expires_at=payload.expires_at,
        identity_and_live_person_match=payload.identity_and_live_person_match,
    )


@router.put("/driver-safety-verifications/{verification_id}/review")
async def review_driver_safety_verification(
    verification_id: str,
    payload: DriverSafetyEvidenceReviewPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.driver_safety_verification_service import DriverSafetyVerificationService
    return await DriverSafetyVerificationService(db).review(
        verification_id=verification_id,
        admin_id=admin.id,
        decision=payload.decision,
        review_notes=payload.review_notes,
    )


@router.put("/driver-safety-verifications/{verification_id}/revoke")
async def revoke_driver_safety_verification(
    verification_id: str,
    payload: DriverSafetyEvidenceRevocationPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.driver_safety_verification_service import DriverSafetyVerificationService
    return await DriverSafetyVerificationService(db).revoke(
        verification_id=verification_id,
        admin_id=admin.id,
        reason=payload.reason,
    )


@router.get("/drivers/{driver_id}/documents")
async def list_driver_documents(
    driver_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    return await AdminGovernanceService(db).list_driver_documents(driver_id)

@router.put("/drivers/{driver_id}/documents/{document_id}")
async def review_driver_document(
    driver_id: str,
    document_id: str,
    payload: DriverDocumentReviewPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    notes = (payload.review_notes or payload.reason or "").strip()
    return await AdminGovernanceService(db).review_document(
        admin_id=admin.id,
        document_id=document_id,
        status=payload.verification_status,
        reason=notes,
        driver_id=driver_id,
        revocation_justification=payload.revocation_justification,
    )

@router.get("/driver-documents/{document_id}/content")
async def download_driver_document(
    document_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from fastapi.responses import Response
    content, mime_type, filename = await AdminGovernanceService(db).driver_document_content(document_id)
    return Response(
        content=content,
        media_type=mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )

@router.put("/driver-documents/{document_id}/review")
async def review_driver_document_legacy(
    document_id: str,
    payload: DriverDocumentReviewPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    notes = (payload.review_notes or payload.reason or "").strip()
    return await AdminGovernanceService(db).review_document(
        admin_id=admin.id,
        document_id=document_id,
        status=payload.verification_status,
        reason=notes,
        revocation_justification=payload.revocation_justification,
    )

@router.get("/rides")
async def list_rides(
    ride_id: Optional[str] = Query(None, max_length=64),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    return await AdminGovernanceService(db).list_rides(ride_id or "", status or "", page, limit)

@router.get("/rides/{ride_id}")
async def get_ride_admin_details(
    ride_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    return await AdminGovernanceService(db).ride_timeline(ride_id)

@router.get("/fares")
async def list_fare_rules(
    include_drafts: bool = Query(False),
    city_code: Optional[str] = Query(None, min_length=2, max_length=32),
    district_code: Optional[str] = Query(None, min_length=2, max_length=32),
    service_area_id: Optional[str] = Query(None, min_length=36, max_length=36),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    return await AdminGovernanceService(db).list_fare_rules(
        include_drafts=include_drafts,
        city_code=city_code,
        district_code=district_code,
        service_area_id=service_area_id,
    )

@router.post("/fares")
async def create_fare_rule(
    payload: CreateFareRulePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    service = AdminGovernanceService(db)
    return await service.create_fare_draft(admin.id, {
        "category_id": payload.category_id,
        "service_area_id": payload.service_area_id,
        "city_code": payload.city_code,
        "district_code": payload.district_code,
        "base_fare_cents": payload.base_fare_cents,
        "per_km_cents": payload.per_km_cents, "per_minute_cents": payload.per_minute_cents,
        "minimum_fare_cents": payload.minimum_fare_cents, "surge_multiplier": payload.surge_multiplier,
        "fare_cap_cents": getattr(payload, "fare_cap_cents", None),
        "inter_area_surcharge_cents": payload.inter_area_surcharge_cents,
        "inter_city_surcharge_cents": payload.inter_city_surcharge_cents,
        "inter_state_surcharge_cents": payload.inter_state_surcharge_cents,
        "outside_area_surcharge_cents": payload.outside_area_surcharge_cents,
        "cancellation_fee_cents": payload.cancellation_fee_cents,
        "tax_percentage": payload.tax_percentage,
        "amenities_fee_cents": payload.amenities_fee_cents,
        "grace_waiting_minutes": payload.grace_waiting_minutes,
        "per_minute_waiting_cents": payload.per_minute_waiting_cents,
        "shared_discount_percentage": payload.shared_discount_percentage,
        "effective_from": datetime.now(timezone.utc),
    })

@router.put("/fares/category/{category_id}")
async def update_runtime_fare_rule(
    category_id: str,
    payload: UpdateFareRulePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Admin Runtime Fare Configuration Endpoint:
    Allows real-time updates to live base fare, per km, per minute, min fare, and surge rates
    for any vehicle category directly from backend without creating or releasing a new mobile APK.
    """
    service = AdminGovernanceService(db)
    return await service.update_runtime_fare_rule(
        admin_id=admin.id,
        category_identifier=category_id,
        values=payload.model_dump(exclude_unset=True)
    )

@router.post("/fares/surge")
async def update_runtime_corridor_surge(
    payload: UpdateSurgePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    """
    Admin Dynamic Surge Configuration Endpoint:
    Instantly updates surge multipliers across vehicle categories in real time.
    """
    service = AdminGovernanceService(db)
    return await service.update_runtime_surge(
        admin_id=admin.id,
        surge_multiplier=payload.surge_multiplier,
        category_id=payload.category_id,
        reason=payload.reason or "Corridor surge adjustment"
    )

@router.post("/fares/{rule_id}/approve")
async def approve_fare_draft(
    rule_id: str,
    payload: ApproveFareDraftPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    service = AdminGovernanceService(db)
    return await service.approve_fare_draft(admin.id, rule_id, payload.reason)

@router.post("/fares/{rule_id}/activate")
async def activate_fare_draft(
    rule_id: str,
    payload: ActivateFareDraftPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    service = AdminGovernanceService(db)
    return await service.activate_fare_draft(admin.id, rule_id, payload.effective_from)

# ==================== PHASE 2 ADMIN FEATURES ====================
from backend.application.services.admin_advanced_service import AdminAdvancedService
from backend.application.services.support_chat_service import SupportChatService
from backend.application.services.dispatch_advanced_service import DispatchAdvancedService

class BroadcastPayload(BaseModel):
    title: str = Field(..., json_schema_extra={"example": "Monsoon Fleet Operations Notice"})
    message: str = Field(..., json_schema_extra={"example": "Expect increased surge multipliers across Mumbai South."})
    target_role: str = "ALL"  # ALL, CUSTOMER, DRIVER
    channel: str = "IN_APP"

class SurgeRulePayload(BaseModel):
    zone_name: Optional[str] = None
    zone_id: Optional[str] = None
    category_id: Optional[str] = None
    multiplier: float = Field(..., ge=1.0, le=5.0)
    reason: str
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None

class GeofencePayload(BaseModel):
    name: str
    zone_type: str = "RESTRICTED"  # RESTRICTED, SERVICE_AREA, HIGH_DEMAND
    coordinates: Any  # legacy [{lat,lng}] or GeoJSON Polygon / MultiPolygon
    city_code: Optional[str] = Field(None, min_length=2, max_length=32)
    state_code: Optional[str] = Field(None, min_length=2, max_length=8)
    surge_multiplier: float = 1.0
    is_active: bool = True
    max_trip_distance_km: float = Field(default=50.0, gt=0.0, le=1000.0)
    allow_cross_area_trips: bool = True
    allow_inter_city_trips: bool = True
    allow_inter_state_trips: bool = False
    outside_destination_policy: str = Field(default="DENY")
    max_outside_drop_distance_km: Optional[float] = Field(default=None, gt=0.0, le=1000.0)


class ApproveGeofenceReviewPayload(BaseModel):
    reason: str = Field(..., min_length=10, max_length=1000)


class ServiceAreaCorridorPayload(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    corridor_type: str = Field(default="CROSS_AREA")
    origin_zone_id: Optional[str] = Field(default=None, max_length=36)
    destination_zone_id: Optional[str] = Field(default=None, max_length=36)
    origin_city_code: Optional[str] = Field(default=None, max_length=32)
    destination_city_code: Optional[str] = Field(default=None, max_length=32)
    is_bidirectional: bool = True
    allow_inactive_destination: bool = False
    max_distance_km: Optional[float] = Field(default=None, gt=0.0, le=1000.0)
    inter_area_surcharge_cents: Optional[int] = Field(default=None, ge=0)
    inter_area_surcharge_rupees: Optional[float] = Field(default=None, ge=0.0)
    fare_multiplier: float = Field(default=1.0, ge=0.5, le=5.0)
    per_km_override_cents: Optional[int] = Field(default=None, ge=0)
    is_active: bool = True


class ServiceAreaCorridorUpdatePayload(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=128)
    corridor_type: Optional[str] = Field(default=None)
    origin_zone_id: Optional[str] = Field(default=None, max_length=36)
    destination_zone_id: Optional[str] = Field(default=None, max_length=36)
    origin_city_code: Optional[str] = Field(default=None, max_length=32)
    destination_city_code: Optional[str] = Field(default=None, max_length=32)
    is_bidirectional: Optional[bool] = None
    allow_inactive_destination: Optional[bool] = None
    max_distance_km: Optional[float] = Field(default=None, gt=0.0, le=1000.0)
    inter_area_surcharge_cents: Optional[int] = Field(default=None, ge=0)
    inter_area_surcharge_rupees: Optional[float] = Field(default=None, ge=0.0)
    fare_multiplier: Optional[float] = Field(default=None, ge=0.5, le=5.0)
    per_km_override_cents: Optional[int] = Field(default=None, ge=0)
    is_active: Optional[bool] = None

class GeofencePreviewPayload(BaseModel):
    coordinates: Any  # legacy [{lat,lng}] or GeoJSON Polygon / MultiPolygon
    zone_id: Optional[str] = None

class DriverServiceAreaRequestApprovalPayload(BaseModel):
    service_area_id: str = Field(..., min_length=1, max_length=36)


class DriverServiceAreaRequestRejectionPayload(BaseModel):
    reason: str = Field(..., min_length=8, max_length=1000)


class VerifyPointPayload(BaseModel):
    latitude: float
    longitude: float

class CommissionRulePayload(BaseModel):
    rule_name: str
    category_id: str = Field(..., min_length=1, max_length=36)
    commission_percentage: float = Field(..., ge=0.0, le=100.0)
    fixed_cut_cents: int = 0
    reason: str = Field(..., min_length=12, max_length=1000)


class CommissionReviewerAccessPayload(BaseModel):
    enabled: bool

class CommissionRuleReviewPayload(BaseModel):
    approve: bool
    reason: str = Field(..., min_length=10, max_length=1000)

class PayoutRejectPayload(BaseModel):
    rejection_reason: str = Field(..., min_length=3)

class PayoutSettlePayload(BaseModel):
    settlement_reference: Optional[str] = Field(None, min_length=3)
    confirmation_notes: Optional[str] = Field(None, max_length=240)

class PayoutManualTransferPayload(BaseModel):
    settlement_reference: str = Field(..., min_length=8, max_length=128)
    evidence_notes: Optional[str] = Field(None, max_length=240)

class PayoutConfirmManualTransferPayload(BaseModel):
    confirmation_notes: Optional[str] = Field(None, max_length=240)

class PayoutFailPayload(BaseModel):
    failure_reason: str = Field(..., min_length=4, max_length=500)

# 1. Unified Customer + Driver Support Inbox
class AdminSupportMessagePayload(BaseModel):
    message_text: str = Field(..., min_length=1, max_length=4000)
    is_internal_only: bool = False


class AdminLegacyDriverReplyPayload(BaseModel):
    message_text: str = Field(..., min_length=1, max_length=4000)
    status: Optional[str] = Field(None, pattern="^(OPEN|IN_REVIEW|RESOLVED)$")


@router.get("/support/tickets")
async def list_all_support_tickets(
    status: Optional[str] = None,
    audience: Optional[str] = Query(None, pattern="^(CUSTOMER|DRIVER)$"),
    limit: int = Query(100, ge=1, le=300),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    latest_message = (
        select(SupportMessage.message)
        .where(SupportMessage.ticket_id == SupportTicket.id)
        .order_by(SupportMessage.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    latest_sender_role = (
        select(SupportMessage.sender_role)
        .where(SupportMessage.ticket_id == SupportTicket.id)
        .order_by(SupportMessage.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    unread_count = (
        select(func.count(SupportMessage.id))
        .where(
            SupportMessage.ticket_id == SupportTicket.id,
            SupportMessage.sender_role.in_(["CUSTOMER", "DRIVER"]),
            SupportMessage.is_internal_only.is_(False),
            SupportMessage.read_at.is_(None)
        )
        .correlate(SupportTicket)
        .scalar_subquery()
    )
    stmt = (
        select(SupportTicket, User, latest_message, latest_sender_role, unread_count)
        .join(User, User.id == SupportTicket.user_id)
        .order_by(SupportTicket.updated_at.desc(), SupportTicket.created_at.desc())
        .limit(limit)
    )
    if status:
        stmt = stmt.where(SupportTicket.status == status.upper())
    if audience == "CUSTOMER":
        stmt = stmt.where(func.lower(User.role) == "customer")
    elif audience == "DRIVER":
        stmt = stmt.where(func.lower(User.role) == "driver")

    rows = (await db.execute(stmt)).all()
    tickets = [
        {
            "id": ticket.id,
            "ticket_number": ticket.ticket_number,
            "complaint_reference_number": ticket.complaint_reference_number,
            "user_id": ticket.user_id,
            "user_name": owner.full_name,
            "user_role": (owner.role or "customer").upper(),
            "phone_masked": f"••••{(owner.phone_number or '')[-4:]}",
            "ride_id": ticket.ride_id,
            "subject": ticket.subject,
            "category": ticket.category,
            "status": ticket.status,
            "priority": ticket.priority,
            "assigned_squad": ticket.assigned_squad,
            "language_preference": ticket.language_preference,
            "is_escalated": ticket.is_escalated,
            "assigned_to": ticket.assigned_admin_id,
            "last_message": (last_message or "")[:240],
            "last_sender_role": last_sender_role or "",
            "unread_count": int(unread or 0),
            "legacy": False,
            "created_at": ticket.created_at.isoformat(),
            "updated_at": ticket.updated_at.isoformat() if ticket.updated_at else ticket.created_at.isoformat()
        }
        for ticket, owner, last_message, last_sender_role, unread in rows
    ]

    # Historical Driver Help Desk rows pre-date the unified support_messages model.
    # Surface them in this inbox with a legacy marker and keep their existing reply endpoint.
    from backend.domain.models import DriverOnboardingTicket
    legacy_query = (
        select(DriverOnboardingTicket, DriverProfile, User)
        .join(DriverProfile, DriverOnboardingTicket.driver_id == DriverProfile.id)
        .join(User, DriverProfile.user_id == User.id)
        .order_by(DriverOnboardingTicket.created_at.desc())
        .limit(limit)
    )
    if audience in (None, "DRIVER"):
        legacy_rows = (await db.execute(legacy_query)).all()
        tickets.extend(
            {
                "id": f"legacy-driver:{legacy.id}",
                "legacy_driver_ticket_id": legacy.id,
                "ticket_number": f"LEGACY-{legacy.id[:8].upper()}",
                "user_id": owner.id,
                "user_name": owner.full_name,
                "user_role": "DRIVER",
                "phone_masked": f"••••{(owner.phone_number or '')[-4:]}",
                "ride_id": None,
                "subject": legacy.subject,
                "category": "DRIVER_SUPPORT",
                "status": legacy.status,
                "priority": "MEDIUM",
                "assigned_squad": "FLEET_OPERATIONS",
                "last_message": legacy.admin_response or legacy.message,
                "last_sender_role": "ADMIN" if legacy.admin_response else "DRIVER",
                "unread_count": 0,
                "legacy": True,
                "created_at": legacy.created_at.isoformat() if legacy.created_at else "",
                "updated_at": legacy.resolved_at.isoformat() if legacy.resolved_at else legacy.created_at.isoformat()
            }
            for legacy, _driver, owner in legacy_rows
        )
    if status:
        tickets = [row for row in tickets if str(row["status"]).upper() == status.upper()]
    return sorted(tickets, key=lambda row: row.get("updated_at") or row.get("created_at") or "", reverse=True)[:limit]


@router.get("/support/tickets/{ticket_id}")
async def get_admin_support_ticket(
    ticket_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.support_chat_service import SupportChatService
    if ticket_id.startswith("legacy-driver:"):
        from backend.domain.models import DriverOnboardingTicket, DriverProfile
        legacy_id = ticket_id.split(":", 1)[1]
        row = (await db.execute(
            select(DriverOnboardingTicket, DriverProfile, User)
            .join(DriverProfile, DriverOnboardingTicket.driver_id == DriverProfile.id)
            .join(User, DriverProfile.user_id == User.id)
            .where(DriverOnboardingTicket.id == legacy_id)
        )).first()
        if not row:
            raise HTTPException(status_code=404, detail="Legacy driver support ticket not found.")
        legacy, _driver, owner = row
        messages = [{
            "id": f"legacy-driver-message:{legacy.id}",
            "sender_user_id": owner.id,
            "sender_role": "DRIVER",
            "message": legacy.message,
            "message_text": legacy.message,
            "is_internal_only": False,
            "created_at": legacy.created_at.isoformat() if legacy.created_at else ""
        }]
        if legacy.admin_response:
            messages.append({
                "id": f"legacy-admin-message:{legacy.id}",
                "sender_user_id": admin.id,
                "sender_role": "ADMIN",
                "message": legacy.admin_response,
                "message_text": legacy.admin_response,
                "is_internal_only": False,
                "created_at": legacy.resolved_at.isoformat() if legacy.resolved_at else ""
            })
        return {
            "id": ticket_id,
            "legacy": True,
            "legacy_driver_ticket_id": legacy.id,
            "ticket_number": f"LEGACY-{legacy.id[:8].upper()}",
            "user_id": owner.id,
            "user_name": owner.full_name,
            "user_role": "DRIVER",
            "subject": legacy.subject,
            "category": "DRIVER_SUPPORT",
            "status": legacy.status,
            "messages": messages
        }
    return await SupportChatService.get_ticket_with_messages(
        session=db, ticket_id=ticket_id, current_user_id=admin.id, is_staff=True
    )


@router.post("/support/tickets/{ticket_id}/messages")
async def reply_to_support_ticket(
    ticket_id: str,
    payload: AdminSupportMessagePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    if ticket_id.startswith("legacy-driver:"):
        raise HTTPException(status_code=409, detail="Use the legacy driver ticket reply workflow for this historical ticket.")
    from backend.application.services.support_chat_service import SupportChatService
    msg = await SupportChatService.post_ticket_message(
        session=db,
        ticket_id=ticket_id,
        sender_user_id=admin.id,
        message_text=payload.message_text,
        is_internal_only=payload.is_internal_only,
        is_staff=True
    )
    await db.commit()
    return {"status": "SENT", "message_id": msg.id, "sender_role": msg.sender_role, "created_at": msg.created_at.isoformat()}


@router.post("/support/tickets/{ticket_id}/read")
async def mark_admin_support_ticket_read(
    ticket_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    if ticket_id.startswith("legacy-driver:"):
        return {"status": "READ", "updated": 0}
    result = await db.execute(
        update(SupportMessage)
        .where(
            SupportMessage.ticket_id == ticket_id,
            SupportMessage.sender_role.in_(["CUSTOMER", "DRIVER"]),
            SupportMessage.is_internal_only.is_(False),
            SupportMessage.read_at.is_(None)
        )
        .values(read_at=datetime.now(timezone.utc))
    )
    await db.commit()
    return {"status": "READ", "updated": result.rowcount or 0}


@router.post("/support/legacy-driver-tickets/{ticket_id}/reply")
async def reply_to_legacy_driver_ticket(
    ticket_id: str,
    payload: AdminLegacyDriverReplyPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.driver_onboarding_service import DriverOnboardingService
    ticket = await DriverOnboardingService(db).review_onboarding_ticket(
        ticket_id=ticket_id,
        ticket_status=payload.status or "IN_REVIEW",
        admin_response=payload.message_text
    )
    return {"status": "SENT", **ticket}


@router.put("/support/tickets/{ticket_id}/status")
async def update_support_ticket_status(
    ticket_id: str,
    status_val: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    ticket = await SupportChatService.admin_update_ticket(db, ticket_id, status_val=status_val, assigned_to=admin.id)
    await db.commit()
    return {"status": "UPDATED", "ticket_id": ticket.id, "ticket_status": ticket.status}

@router.post("/support/tickets/{ticket_id}/internal-note")
async def add_internal_support_note(
    ticket_id: str,
    note: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    msg = await SupportChatService.post_ticket_message(
        session=db,
        ticket_id=ticket_id,
        sender_user_id=admin.id,
        message_text=note,
        is_internal_only=True,
        is_staff=True
    )
    await db.commit()
    return {"status": "NOTE_ADDED", "message_id": msg.id}

# 2. Broadcast Notifications
@router.post("/broadcasts")
async def send_broadcast_notification(
    payload: BroadcastPayload,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    result = await AdminFinanceSupportService(db).create_broadcast(
        admin.id, payload.title, payload.message, payload.target_role, None, {}, None, False, channel=payload.channel)
    return {**result, "broadcast_id": result["id"], "recipient_count": result["eligible_count"]}

@router.get("/broadcasts")
async def list_broadcast_notifications(
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).broadcasts()

class LocationRetentionUpdatePayload(BaseModel):
    category: str
    retention_ttl_days: int = Field(..., ge=7, le=1095)

class LocationRetentionPurgePayload(BaseModel):
    category: str = "DRIVER_RAW_TELEMETRY"
    dry_run: bool = True

class AdminRoadRestrictionPayload(BaseModel):
    title: str = Field(..., min_length=3, max_length=128)
    description: str = Field(..., min_length=5, max_length=512)
    restriction_type: str = Field("ROAD_CLOSURE", pattern="^(ROAD_CLOSURE|VIP_CORRIDOR|MONSOON_WATERLOGGING|ZERO_EMISSION_ONLY)$")
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_meters: float = Field(500.0, ge=50, le=10000)
    starts_at: Optional[datetime] = None
    ends_at: Optional[datetime] = None

# 3. Heat Map Monitor (Feature 440: Time Filtered Demand & Supply)
@router.get("/heat-map/monitor")
async def get_admin_heat_map(
    window_hours: int = Query(2, ge=1, le=72),
    metric: str = Query("demand", pattern="^(demand|supply)$"),
    minimum_count: int = Query(5, ge=5, le=100),
    time_filter: str = Query("ALL_DAY", pattern="^(ALL_DAY|MORNING_RUSH|AFTERNOON_LULL|EVENING_GALA|LATE_NIGHT)$"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).get_demand_heatmap_filtered(time_filter, window_hours, metric, minimum_count)

# Feature 441. Driver density map with privacy aggregation
@router.get("/location-ops/driver-density")
async def driver_density_map(
    resolution_km: float = Query(2.0, ge=0.5, le=10.0),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).get_driver_density_privacy_grid(resolution_km)

# Feature 444. Driver GPS spoofing risk signals
@router.get("/location-ops/spoof-signals")
async def get_spoofing_signals(
    driver_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).get_driver_spoofing_signals(driver_id, limit)

# Feature 447. Location data retention controls
@router.get("/location-ops/retention-controls")
async def get_location_retention_controls(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).get_location_retention_controls()

@router.put("/location-ops/retention-controls")
async def update_location_retention_controls(
    payload: LocationRetentionUpdatePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).update_location_retention_controls(payload.category, payload.retention_ttl_days)

@router.post("/location-ops/retention-purge")
async def purge_location_records(
    payload: LocationRetentionPurgePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).run_location_retention_purge(payload.category, payload.dry_run)

# Feature 448. Location event quality dashboard
@router.get("/location-ops/quality")
async def location_quality_dashboard(
    window_hours: int = Query(24, ge=1, le=168),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).admin_location_quality(window_hours)

# Feature 426. Live map provider health check
@router.get("/location-ops/provider-health")
async def location_provider_health(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).get_live_map_provider_health()

# Feature 436. Road restrictions management
@router.get("/location-ops/road-restrictions")
async def list_admin_road_restrictions(
    latitude: float = Query(28.6139, ge=-90, le=90),
    longitude: float = Query(77.2090, ge=-180, le=180),
    radius_km: float = Query(50.0, ge=1.0, le=200.0),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.location_ops_service import LocationOpsService
    return await LocationOpsService(db).list_road_restrictions(latitude, longitude, radius_km)

@router.post("/location-ops/road-restrictions")
async def create_road_restriction(
    payload: AdminRoadRestrictionPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import RoadRestriction
    row = RoadRestriction(
        title=payload.title,
        description=payload.description,
        restriction_type=payload.restriction_type,
        latitude=payload.latitude,
        longitude=payload.longitude,
        radius_meters=payload.radius_meters,
        starts_at=payload.starts_at or datetime.now(timezone.utc),
        ends_at=payload.ends_at
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"created": True, "id": row.id, "title": row.title}

# 4. Surge Pricing Config
@router.post("/surge/rules")
async def create_surge_rule(
    payload: SurgeRulePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    zone_id = payload.zone_id
    if zone_id is None and payload.zone_name:
        from sqlalchemy import select
        from backend.domain.models import GeofenceZone
        zone = (await db.execute(select(GeofenceZone).where(GeofenceZone.name == payload.zone_name))).scalar_one_or_none()
        zone_id = zone.id if zone else None
    rule = await AdminAdvancedService.create_surge_rule(
        session=db,
        zone_id=zone_id,
        category_id=payload.category_id,
        multiplier=payload.multiplier,
        reason=payload.reason,
        admin_user_id=admin.id,
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
    )
    await db.commit()
    return {"status": "CREATED", "rule_id": rule.id, "multiplier": rule.multiplier}

@router.get("/surge/rules")
async def list_surge_rules(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    rules = await AdminAdvancedService.list_surge_rules(db)
    zone_ids = {r.zone_id for r in rules if r.zone_id}
    zone_names: Dict[str, str] = {}
    if zone_ids:
        zone_rows = (await db.execute(
            select(GeofenceZone.id, GeofenceZone.name).where(GeofenceZone.id.in_(zone_ids))
        )).all()
        zone_names = {row.id: row.name for row in zone_rows}
    return [
        {
            "id": r.id,
            "zone_id": r.zone_id,
            "zone_name": zone_names.get(r.zone_id) if r.zone_id else None,
            "category_id": r.category_id,
            "multiplier": r.multiplier,
            "max_multiplier": r.max_multiplier,
            "reason": r.reason,
            "starts_at": r.starts_at.isoformat() if r.starts_at else None,
            "ends_at": r.ends_at.isoformat() if r.ends_at else None,
            "is_active": r.is_active
        }
        for r in rules
    ]

# 5. Geo-Fencing
@router.post("/geofences")
async def create_geofence(
    payload: GeofencePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    is_service_area = payload.zone_type.strip().upper() == "SERVICE_AREA"
    if is_service_area and "is_active" in payload.model_fields_set and payload.is_active:
        raise HTTPException(409, "SERVICE_AREA polygons must be created as DRAFT and activated through review and approval.")
    result = await AdminGovernanceService(db).save_geofence(admin.id, None, {
        "name": payload.name,
        "zone_type": payload.zone_type,
        "city_code": payload.city_code,
        "state_code": payload.state_code,
        "coordinates": payload.coordinates,
        "surge_multiplier": payload.surge_multiplier,
        "is_active": False if is_service_area else payload.is_active,
        "max_trip_distance_km": payload.max_trip_distance_km,
        "allow_cross_area_trips": payload.allow_cross_area_trips,
        "allow_inter_city_trips": payload.allow_inter_city_trips,
        "allow_inter_state_trips": payload.allow_inter_state_trips,
        "outside_destination_policy": payload.outside_destination_policy,
        "max_outside_drop_distance_km": payload.max_outside_drop_distance_km,
    })
    return {**result, "status": "DRAFT" if is_service_area else "CREATED", "zone_id": result["id"]}

@router.post("/geofences/preview")
async def preview_geofence(
    payload: GeofencePreviewPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    overlaps = await AdminGovernanceService(db).geofence_preview(payload.coordinates, payload.zone_id)
    return {"overlap_warnings": overlaps}

@router.put("/geofences/{zone_id}")
async def update_geofence(
    zone_id: str,
    payload: GeofencePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    existing = await db.get(GeofenceZone, zone_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Geofence zone not found.")
    if existing.zone_type == "SERVICE_AREA":
        if existing.workflow_status != "DRAFT" or existing.is_active:
            raise HTTPException(409, "Only inactive DRAFT service areas can be edited.")
        if "is_active" in payload.model_fields_set and payload.is_active:
            raise HTTPException(409, "SERVICE_AREA activation must use the approved activation workflow.")
        if payload.zone_type.strip().upper() != "SERVICE_AREA":
            raise HTTPException(409, "A SERVICE_AREA cannot be converted through the draft editor.")
    result = await AdminGovernanceService(db).save_geofence(admin.id, zone_id, {
        "name": payload.name,
        "zone_type": payload.zone_type,
        "city_code": payload.city_code,
        "state_code": payload.state_code,
        "coordinates": payload.coordinates,
        "surge_multiplier": payload.surge_multiplier,
        "is_active": False if existing.zone_type == "SERVICE_AREA" else payload.is_active,
        "max_trip_distance_km": payload.max_trip_distance_km,
        "allow_cross_area_trips": payload.allow_cross_area_trips,
        "allow_inter_city_trips": payload.allow_inter_city_trips,
        "allow_inter_state_trips": payload.allow_inter_state_trips,
        "outside_destination_policy": payload.outside_destination_policy,
        "max_outside_drop_distance_km": payload.max_outside_drop_distance_km,
    })
    status = result.get("workflow_status") if existing.zone_type == "SERVICE_AREA" else ("UPDATED" if result["is_active"] else "DEACTIVATED")
    return {**result, "status": status, "zone_id": result["id"]}


@router.post("/geofences/{zone_id}/submit")
async def submit_geofence_for_review(
    zone_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).submit_geofence_review(admin.id, zone_id)


@router.post("/geofences/{zone_id}/approve")
async def approve_geofence_review(
    zone_id: str,
    payload: ApproveGeofenceReviewPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).approve_geofence_review(admin.id, zone_id, payload.reason)


@router.post("/geofences/{zone_id}/activate")
async def activate_approved_geofence(
    zone_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).activate_approved_geofence(admin.id, zone_id)


@router.delete("/geofences/{zone_id}")
async def deactivate_geofence(
    zone_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).delete_geofence(admin.id, zone_id)


@router.post("/geofences/import/india-districts", status_code=status.HTTP_202_ACCEPTED)
async def import_india_district_booking_areas(
    file: UploadFile = File(...),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Queue an owner-authorized district import; processing is durable and asynchronous."""
    filename = (file.filename or "").strip()
    lowered = filename.lower()
    if not (lowered.endswith(".geojson.gz") or lowered.endswith(".json.gz") or lowered.endswith(".gz")):
        await file.close()
        raise HTTPException(415, "Upload the compressed India District GeoJSON.GZ file.")
    from backend.application.services.india_district_import_service import MAX_COMPRESSED_BYTES
    from backend.domain.models import IndiaDistrictImportJob
    if file.size is not None and file.size > MAX_COMPRESSED_BYTES:
        await file.close()
        raise HTTPException(413, "Compressed India district file exceeds the 60 MiB upload limit.")
    payload = await file.read(MAX_COMPRESSED_BYTES + 1)
    await file.close()
    if not payload or len(payload) > MAX_COMPRESSED_BYTES:
        raise HTTPException(413 if len(payload) > MAX_COMPRESSED_BYTES else 400,
                            "Compressed India district file is empty or exceeds the 60 MiB upload limit.")

    active_job = (await db.execute(
        select(IndiaDistrictImportJob).where(
            IndiaDistrictImportJob.status.in_(["QUEUED", "PROCESSING"])
        ).order_by(IndiaDistrictImportJob.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    if active_job:
        raise HTTPException(409, detail={
            "message": "An India district import is already queued or processing.",
            "job_id": active_job.id,
            "status_url": f"/api/v1/admin/geofences/import/india-districts/{active_job.id}",
        })

    job_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    db.add(IndiaDistrictImportJob(
        id=job_id,
        submitted_by=admin.id,
        source_filename=filename[:255],
        payload_gzip=payload,
        status="QUEUED",
        attempts=0,
        created_at=now,
        updated_at=now,
    ))
    await db.commit()
    return {
        "status": "QUEUED",
        "job_id": job_id,
        "source_filename": filename,
        "message": "District dataset accepted. Validation and atomic import are running in the background.",
        "status_url": f"/api/v1/admin/geofences/import/india-districts/{job_id}",
    }


def _serialize_india_district_import_status(job):
    result = json.loads(job["result_json"]) if job["result_json"] else None
    return {
        "job_id": job["id"],
        "status": job["status"],
        "attempts": int(job["attempts"] or 0),
        "source_filename": job["source_filename"],
        "created_at": job["created_at"].isoformat() if job["created_at"] else None,
        "started_at": job["started_at"].isoformat() if job["started_at"] else None,
        "completed_at": job["completed_at"].isoformat() if job["completed_at"] else None,
        "result": result,
        "error": job["error_message"] if job["status"] == "FAILED" else None,
    }


@router.get("/geofences/import/india-districts/latest")
async def get_latest_india_district_import_status(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Restore the latest district-import status for the authenticated administrator."""
    from backend.domain.models import IndiaDistrictImportJob

    # Keep this query owner-scoped and exclude the potentially 60 MiB upload payload.
    job = (await db.execute(
        select(
            IndiaDistrictImportJob.id,
            IndiaDistrictImportJob.status,
            IndiaDistrictImportJob.attempts,
            IndiaDistrictImportJob.source_filename,
            IndiaDistrictImportJob.created_at,
            IndiaDistrictImportJob.started_at,
            IndiaDistrictImportJob.completed_at,
            IndiaDistrictImportJob.result_json,
            IndiaDistrictImportJob.error_message,
        )
        .where(IndiaDistrictImportJob.submitted_by == admin.id)
        .order_by(IndiaDistrictImportJob.created_at.desc())
        .limit(1)
    )).mappings().one_or_none()
    if job is None:
        return {"job": None}

    payload = _serialize_india_district_import_status(job)
    payload["status_url"] = f"/api/v1/admin/geofences/import/india-districts/{job['id']}"
    return {"job": payload}


@router.get("/geofences/import/india-districts/{job_id}")
async def get_india_district_import_status(
    job_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import IndiaDistrictImportJob
    # The queued upload may be up to 60 MiB. A status poll must never hydrate
    # payload_gzip; select only the small fields included in the response.
    job = (await db.execute(
        select(
            IndiaDistrictImportJob.id,
            IndiaDistrictImportJob.status,
            IndiaDistrictImportJob.attempts,
            IndiaDistrictImportJob.source_filename,
            IndiaDistrictImportJob.created_at,
            IndiaDistrictImportJob.started_at,
            IndiaDistrictImportJob.completed_at,
            IndiaDistrictImportJob.result_json,
            IndiaDistrictImportJob.error_message,
        ).where(IndiaDistrictImportJob.id == job_id)
    )).mappings().one_or_none()
    if job is None:
        raise HTTPException(404, "District import job not found.")
    return _serialize_india_district_import_status(job)


@router.get("/geofences")
async def list_geofences(
    include_geometry: bool = Query(False),
    state_code: Optional[str] = Query(None, min_length=2, max_length=8),
    city_code: Optional[str] = Query(None, min_length=2, max_length=32),
    zone_type: Optional[str] = Query(None, min_length=3, max_length=32),
    limit: int = Query(1000, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).list_geofences(
        include_geometry=include_geometry,
        state_code=state_code,
        city_code=city_code,
        zone_type=zone_type,
        limit=limit,
        offset=offset,
    )


@router.get("/geofences/{zone_id}")
async def get_geofence_detail(
    zone_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).get_geofence_detail(zone_id)


@router.get("/service-area-corridors")
async def list_service_area_corridors(
    active_only: bool = Query(False),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).list_corridors(active_only=active_only)


@router.post("/service-area-corridors", status_code=status.HTTP_201_CREATED)
async def create_service_area_corridor(
    payload: ServiceAreaCorridorPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).save_corridor(admin.id, None, payload.model_dump())


@router.patch("/service-area-corridors/{corridor_id}")
async def update_service_area_corridor(
    corridor_id: str,
    payload: ServiceAreaCorridorUpdatePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).save_corridor(admin.id, corridor_id, payload.model_dump(exclude_unset=True))


@router.delete("/service-area-corridors/{corridor_id}")
async def deactivate_service_area_corridor(
    corridor_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).delete_corridor(admin.id, corridor_id)


@router.get("/service-areas/coverage-monitor")
async def monitor_service_area_coverage(
    min_online_drivers: int = Query(2, ge=1, le=100),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await AdminGovernanceService(db).coverage_monitor(min_online_drivers=min_online_drivers)

@router.put("/drivers/{driver_id}/service-areas/{service_area_id}")
async def assign_driver_to_service_area(
    driver_id: str,
    service_area_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import DriverServiceAreaAssignment, GeofenceZone
    driver = await db.get(DriverProfile, driver_id)
    zone = await db.get(GeofenceZone, service_area_id)
    if not driver:
        raise HTTPException(status_code=404, detail="Driver profile not found.")
    if driver.approval_status != "APPROVED":
        raise HTTPException(status_code=409, detail="Only approved drivers can be assigned to an operational service area.")
    driver_user = await db.get(User, driver.user_id)
    if not driver_user or not driver_user.is_active:
        raise HTTPException(status_code=409, detail="Inactive driver accounts cannot be assigned to a service area.")
    if (
        not zone
        or not zone.is_active
        or zone.zone_type != "SERVICE_AREA"
        or str(zone.workflow_status or "").strip().upper() != "ACTIVE"
    ):
        raise HTTPException(
            status_code=409,
            detail="Only an approved ACTIVE SERVICE_AREA polygon can receive driver assignments.",
        )
    assignment = (await db.execute(select(DriverServiceAreaAssignment).where(
        DriverServiceAreaAssignment.driver_id == driver_id,
        DriverServiceAreaAssignment.service_area_id == service_area_id,
    ))).scalar_one_or_none()
    if assignment is None:
        assignment = DriverServiceAreaAssignment(
            driver_id=driver_id,
            service_area_id=service_area_id,
            is_active=True,
            assigned_by_user_id=admin.id,
        )
        db.add(assignment)
    else:
        assignment.is_active = True
        assignment.revoked_at = None
        assignment.assigned_by_user_id = admin.id
    from backend.domain.models import GeofenceZoneAudit
    db.add(GeofenceZoneAudit(
        zone_id=service_area_id,
        admin_user_id=admin.id,
        action="DRIVER_AREA_ASSIGNED",
        new_state_json=json.dumps({"driver_id": driver_id, "is_active": True}),
    ))
    await db.commit()
    return {"driver_id": driver_id, "service_area_id": service_area_id, "is_active": True}


@router.get("/drivers/{driver_id}/service-areas")
async def list_driver_service_areas(
    driver_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import DriverServiceAreaAssignment, GeofenceZone
    if not await db.get(DriverProfile, driver_id):
        raise HTTPException(status_code=404, detail="Driver profile not found.")
    rows = (await db.execute(
        select(DriverServiceAreaAssignment, GeofenceZone)
        .join(GeofenceZone, GeofenceZone.id == DriverServiceAreaAssignment.service_area_id)
        .where(DriverServiceAreaAssignment.driver_id == driver_id)
        .order_by(GeofenceZone.name)
    )).all()
    return [
        {"service_area_id": assignment.service_area_id, "name": zone.name, "city_code": zone.city_code,
         "is_active": assignment.is_active, "assigned_at": assignment.assigned_at.isoformat(),
         "revoked_at": assignment.revoked_at.isoformat() if assignment.revoked_at else None}
        for assignment, zone in rows
    ]


@router.delete("/drivers/{driver_id}/service-areas/{service_area_id}")
async def revoke_driver_service_area(
    driver_id: str,
    service_area_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import DriverServiceAreaAssignment
    assignment = (await db.execute(select(DriverServiceAreaAssignment).where(
        DriverServiceAreaAssignment.driver_id == driver_id,
        DriverServiceAreaAssignment.service_area_id == service_area_id,
    ).with_for_update())).scalar_one_or_none()
    if not assignment:
        raise HTTPException(status_code=404, detail="Driver service-area assignment not found.")
    assignment.is_active = False
    assignment.revoked_at = datetime.now(timezone.utc)
    from backend.domain.models import GeofenceZoneAudit
    db.add(GeofenceZoneAudit(
        zone_id=service_area_id,
        admin_user_id=admin.id,
        action="DRIVER_AREA_REVOKED",
        previous_state_json=json.dumps({"driver_id": driver_id, "is_active": True}),
        new_state_json=json.dumps({"driver_id": driver_id, "is_active": False}),
    ))
    await db.commit()
    return {"driver_id": driver_id, "service_area_id": service_area_id, "is_active": False}


@router.post("/geofences/verify-point")
async def verify_point_in_geofence(
    payload: VerifyPointPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    return await AdminAdvancedService.check_location_geofence(db, payload.latitude, payload.longitude)

# 6. Driver Payouts Approval & Settlement
@router.get("/payouts")
async def list_payouts(
    status: Optional[str] = None,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    payouts = await AdminAdvancedService.list_payout_requests(db, status_filter=status)
    from backend.domain.models import DriverCommissionSettlement
    settlements_by_payout = {}
    if payouts:
        settlements = (
            await db.execute(
                select(DriverCommissionSettlement).where(
                    DriverCommissionSettlement.payout_request_id.in_([p.id for p in payouts])
                )
            )
        ).scalars().all()
        settlements_by_payout = {item.payout_request_id: item for item in settlements}
    return [
        {
            "id": p.id,
            "driver_id": p.driver_id,
            "amount_cents": p.amount_cents,
            "commission_settled_cents": settlements_by_payout[p.id].amount_cents if p.id in settlements_by_payout else 0,
            "commission_settled_rupees": round(settlements_by_payout[p.id].amount_cents / 100.0, 2) if p.id in settlements_by_payout else 0.0,
            "status": p.status,
            "execution_mode": p.execution_mode,
            "account_type": p.account_type_snapshot,
            "bank_name": p.bank_name_snapshot,
            "ifsc_code": p.ifsc_code_snapshot,
            "beneficiary_name": p.beneficiary_name_snapshot,
            "bank_account_mask": p.bank_account_masked,
            "bank_account_masked": p.bank_account_masked,
            "requested_at": p.created_at.isoformat(),
            "reviewed_at": p.reviewed_at.isoformat() if p.reviewed_at else None,
            "manual_transfer_initiated_at": p.manual_transfer_initiated_at.isoformat() if p.manual_transfer_initiated_at else None,
            "confirmed_at": p.confirmed_at.isoformat() if p.confirmed_at else None,
            "paid_at": p.paid_at.isoformat() if p.paid_at else None,
            "failed_at": p.failed_at.isoformat() if p.failed_at else None,
            "failure_reason": p.failure_reason,
            "retry_count": p.retry_count or 0,
            "rejection_reason": p.rejection_reason,
            "provider_name": p.provider_name,
            "provider_payout_id": p.provider_payout_id,
            "payout_reference": p.payout_reference or p.settlement_reference,
            "settlement_reference": p.settlement_reference or p.payout_reference
        }
        for p in payouts
    ]

@router.get("/driver-earnings")
async def list_driver_earnings(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Read-only, paginated driver gross earnings and deferred commission overview."""
    from backend.application.services.driver_service import DriverService

    criteria = (User.role.in_(["driver", "DRIVER"]), User.is_active.is_(True))
    total = int(
        await db.scalar(
            select(func.count(DriverProfile.id))
            .join(User, User.id == DriverProfile.user_id)
            .where(*criteria)
        ) or 0
    )
    rows = (
        await db.execute(
            select(DriverProfile, User)
            .join(User, User.id == DriverProfile.user_id)
            .where(*criteria)
            .order_by(DriverProfile.id.asc())
            .offset(offset)
            .limit(limit)
        )
    ).all()

    service = DriverService(db)
    items = []
    for profile, user in rows:
        summary = await service.get_earnings_summary(user.id)
        items.append({
            "driver_id": profile.id,
            "driver_name": user.full_name,
            "currency": summary["currency"],
            "gross_earnings_cents": summary["total_gross_earnings_cents"],
            "commission_accrued_cents": summary["commission_accrued_cents"],
            "commission_outstanding_cents": summary["commission_outstanding_cents"],
            "commission_payable_cents": summary["commission_payable_cents"],
            "commission_receivable_cents": summary["commission_receivable_cents"],
            "commission_snapshot_missing_count": summary["commission_snapshot_missing_count"],
            "wallet_balance_cents": summary["wallet_balance_cents"],
            "withdrawable_balance_cents": summary["withdrawable_balance_cents"],
            "completed_trips": summary["completed_trips"],
        })

    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/payouts/{payout_id}/approve")
async def approve_payout(
    payout_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    payout = await AdminAdvancedService.approve_payout(db, payout_id, admin.id)
    await db.commit()
    return {"status": payout.status, "payout_id": payout.id, "execution_mode": payout.execution_mode}

@router.post("/payouts/{payout_id}/reject")
async def reject_payout(
    payout_id: str,
    payload: PayoutRejectPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    payout = await AdminAdvancedService.reject_payout(db, payout_id, admin.id, payload.rejection_reason)
    await db.commit()
    return {"status": payout.status, "payout_id": payout.id}

@router.post("/payouts/{payout_id}/manual-transfer")
async def initiate_manual_transfer(
    payout_id: str,
    payload: PayoutManualTransferPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.payout_execution_service import PayoutExecutionService
    payout = await PayoutExecutionService.initiate_manual_transfer(
        db,
        payout_id=payout_id,
        admin_user_id=admin.id,
        settlement_reference=payload.settlement_reference,
        evidence_notes=payload.evidence_notes,
    )
    await db.commit()
    return {
        "status": payout.status,
        "payout_id": payout.id,
        "execution_mode": payout.execution_mode,
        "settlement_reference": payout.settlement_reference,
    }

@router.post("/payouts/{payout_id}/confirm-manual-transfer")
async def confirm_manual_transfer(
    payout_id: str,
    payload: Optional[PayoutConfirmManualTransferPayload] = None,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.payout_execution_service import PayoutExecutionService
    payout = await PayoutExecutionService.confirm_manual_transfer(
        db,
        payout_id=payout_id,
        admin_user_id=admin.id,
        confirmation_notes=payload.confirmation_notes if payload else None,
    )
    await db.commit()
    return {
        "status": payout.status,
        "payout_id": payout.id,
        "settlement_reference": payout.settlement_reference,
        "paid_at": payout.paid_at.isoformat() if payout.paid_at else None,
    }

@router.post("/payouts/{payout_id}/execute")
async def execute_provider_payout(
    payout_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.payout_execution_service import PayoutExecutionService
    payout = await PayoutExecutionService.execute_provider_payout(
        db, payout_id=payout_id, admin_user_id=admin.id
    )
    await db.commit()
    return {
        "status": payout.status,
        "payout_id": payout.id,
        "execution_mode": payout.execution_mode,
        "provider_payout_id": payout.provider_payout_id,
    }

@router.post("/payouts/{payout_id}/reconcile")
async def reconcile_provider_payout(
    payout_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.payout_execution_service import PayoutExecutionService
    payout = await PayoutExecutionService.reconcile_provider_payout(
        db, payout_id=payout_id, admin_user_id=admin.id
    )
    await db.commit()
    return {
        "status": payout.status,
        "payout_id": payout.id,
        "provider_payout_id": payout.provider_payout_id,
        "settlement_reference": payout.settlement_reference,
    }

@router.post("/payouts/{payout_id}/fail")
async def fail_payout(
    payout_id: str,
    payload: PayoutFailPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.payout_execution_service import PayoutExecutionService
    payout = await PayoutExecutionService.fail_payout(
        db, payout_id=payout_id, actor_user_id=admin.id, failure_reason=payload.failure_reason
    )
    await db.commit()
    return {"status": payout.status, "payout_id": payout.id, "failure_reason": payout.failure_reason}

@router.post("/payouts/{payout_id}/retry")
async def retry_payout(
    payout_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.payout_execution_service import PayoutExecutionService
    payout = await PayoutExecutionService.retry_failed_payout(
        db, payout_id=payout_id, admin_user_id=admin.id
    )
    await db.commit()
    return {"status": payout.status, "payout_id": payout.id, "retry_count": payout.retry_count}

@router.post("/payouts/{payout_id}/settle")
async def settle_payout(
    payout_id: str,
    payload: PayoutSettlePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    payout = await AdminAdvancedService.mark_payout_paid(db, payout_id, admin.id, payload.settlement_reference or "")
    await db.commit()
    return {"status": payout.status, "payout_id": payout.id, "settlement_reference": payout.payout_reference}

# 7. Commission Settings
@router.get("/commissions/access")
async def get_commission_management_access(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Return commission console capabilities and the live category catalogue."""
    assigned_role_ids = (
        await db.execute(select(AdminUserRole.role_id).where(AdminUserRole.user_id == admin.id))
    ).scalars().all()
    role_rows = (
        await db.execute(select(AdminRole).where(AdminRole.id.in_(assigned_role_ids)))
    ).scalars().all() if assigned_role_ids else []
    can_manage = any(bool(role.is_superuser) for role in role_rows)

    categories = (
        await db.execute(
            select(VehicleCategory)
            .where(VehicleCategory.is_active.is_(True))
            .order_by(VehicleCategory.sort_order.asc(), VehicleCategory.name.asc())
        )
    ).scalars().all()
    return {
        "can_manage": can_manage,
        "can_review": True,
        "categories": [
            {"id": category.id, "code": category.code, "name": category.name}
            for category in categories
        ],
    }


@router.get("/commissions/reviewers")
async def list_commission_reviewers(
    admin: User = Depends(get_current_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """List active, non-superuser admins and their separate commission-review access."""
    reviewer_role = (
        await db.execute(
            select(AdminRole).where(
                AdminRole.name == "Commission Reviewer",
                AdminRole.is_superuser.is_(False),
            )
        )
    ).scalar_one_or_none()
    if reviewer_role is None:
        raise HTTPException(status_code=503, detail="Commission Reviewer role is not provisioned.")

    assigned_ids = (
        await db.execute(
            select(AdminUserRole.user_id).where(AdminUserRole.role_id == reviewer_role.id)
        )
    ).scalars().all()
    superuser_ids = (
        select(AdminUserRole.user_id)
        .join(AdminRole, AdminRole.id == AdminUserRole.role_id)
        .where(AdminRole.is_superuser.is_(True))
    )
    candidates = (
        await db.execute(
            select(User)
            .where(
                func.lower(User.role) == "admin",
                User.is_active.is_(True),
                User.id != admin.id,
                User.id.not_in(superuser_ids),
            )
            .order_by(User.full_name.asc(), User.id.asc())
        )
    ).scalars().all()
    assigned = set(assigned_ids)
    return [
        {
            "user_id": candidate.id,
            "full_name": candidate.full_name,
            "email": candidate.email,
            "is_commission_reviewer": candidate.id in assigned,
        }
        for candidate in candidates
    ]


@router.put("/commissions/reviewers/{user_id}")
async def update_commission_reviewer_access(
    user_id: str,
    payload: CommissionReviewerAccessPayload,
    admin: User = Depends(get_current_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Grant/revoke only the Commission Reviewer role; preserve all other roles."""
    if user_id == admin.id:
        raise HTTPException(status_code=409, detail="The Super Administrator cannot assign commission review access to their own account.")

    candidate = (
        await db.execute(
            select(User).where(
                User.id == user_id,
                func.lower(User.role) == "admin",
                User.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if candidate is None:
        raise HTTPException(status_code=404, detail="Active administrator account not found.")

    is_superuser = (
        await db.execute(
            select(AdminUserRole.id)
            .join(AdminRole, AdminRole.id == AdminUserRole.role_id)
            .where(AdminUserRole.user_id == user_id, AdminRole.is_superuser.is_(True))
            .limit(1)
        )
    ).scalar_one_or_none()
    if is_superuser:
        raise HTTPException(status_code=409, detail="Super Administrators do not need a separate reviewer assignment.")

    reviewer_role = (
        await db.execute(
            select(AdminRole).where(
                AdminRole.name == "Commission Reviewer",
                AdminRole.is_superuser.is_(False),
            )
        )
    ).scalar_one_or_none()
    if reviewer_role is None:
        raise HTTPException(status_code=503, detail="Commission Reviewer role is not provisioned.")

    assignment = (
        await db.execute(
            select(AdminUserRole).where(
                AdminUserRole.user_id == user_id,
                AdminUserRole.role_id == reviewer_role.id,
            )
        )
    ).scalar_one_or_none()

    changed = False
    if payload.enabled and assignment is None:
        db.add(AdminUserRole(user_id=user_id, role_id=reviewer_role.id, assigned_by=admin.id))
        changed = True
    elif not payload.enabled and assignment is not None:
        await db.delete(assignment)
        changed = True

    if changed:
        from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
        AdminFinanceSupportService(db).audit(
            admin.id,
            "COMMISSION_REVIEWER_ACCESS_GRANTED" if payload.enabled else "COMMISSION_REVIEWER_ACCESS_REVOKED",
            "admin_user_roles",
            user_id,
            {"role_id": reviewer_role.id, "role_name": reviewer_role.name, "enabled": payload.enabled},
        )
        await db.commit()

    return {
        "user_id": user_id,
        "is_commission_reviewer": payload.enabled,
        "changed": changed,
    }


@router.post("/commissions")
async def create_commission_rule(
    payload: CommissionRulePayload,
    admin: User = Depends(get_current_super_admin),
    db: AsyncSession = Depends(get_db)
):
    category = await db.get(VehicleCategory, payload.category_id)
    if category is None or not category.is_active:
        raise HTTPException(status_code=404, detail="Active vehicle category not found.")

    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    rule = await AdminFinanceSupportService(db).create_commission_draft(
        admin.id, category.id, payload.commission_percentage, None, payload.reason)
    return {
        "status": "PENDING_APPROVAL",
        "rule_id": rule["id"],
        "version": rule["version"],
        "category_id": category.id,
        "category_name": category.name,
        "commission_percentage": payload.commission_percentage,
    }


@router.get("/commissions")
async def list_commission_rules(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    rules = await AdminFinanceSupportService(db).commission_rules()
    category_ids = {rule.get("category_id") for rule in rules if rule.get("category_id")}
    category_names = {}
    if category_ids:
        category_rows = (
            await db.execute(
                select(VehicleCategory.id, VehicleCategory.name, VehicleCategory.code)
                .where(VehicleCategory.id.in_(category_ids))
            )
        ).all()
        category_names = {
            category_id: {"name": name, "code": code}
            for category_id, name, code in category_rows
        }
    return [
        {
            **rule,
            "commission_percentage": rule["commission_percent"],
            "category_name": category_names.get(rule.get("category_id"), {}).get("name"),
            "category_code": category_names.get(rule.get("category_id"), {}).get("code"),
        }
        for rule in rules
    ]


@router.post("/commissions/{rule_id}/review")
async def review_commission_rule(
    rule_id: str,
    payload: CommissionRuleReviewPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    result = await AdminFinanceSupportService(db).approve_commission_rule(
        admin.id,
        rule_id,
        payload.approve,
        payload.reason,
    )
    return result

# 8. Phase 3: Analytics Reports
@router.get("/reports")
async def get_admin_reports(
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    service = AdminService(db)
    return await service.get_analytics_reports(start_date=start_date, end_date=end_date)

# 9. Phase 3: Audit Logs Viewer
@router.get("/audit-logs")
async def get_admin_audit_logs(
    actor_role: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    target_resource: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    service = AdminService(db)
    return await service.get_audit_logs(
        actor_role=actor_role,
        action=action,
        target_resource=target_resource,
        page=page,
        limit=limit
    )

# 10. Phase 3: Database Backup & Recovery Control
@router.get("/backups")
async def list_database_backups(
    admin: User = Depends(get_current_admin)
):
    from backend.application.services.backup_service import DatabaseBackupService
    service = DatabaseBackupService()
    return service.list_backups()

@router.post("/backups/trigger")
async def trigger_database_backup(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.backup_service import DatabaseBackupService
    from backend.domain.models import AuditLog

    service = DatabaseBackupService(db)
    snapshot_meta = service.generate_snapshot(trigger_source=f"ADMIN:{admin.id}")

    # Audit log
    audit = AuditLog(
        actor_id=admin.id,
        actor_role="admin",
        action="BACKUP_TRIGGERED",
        target_resource="database_backups",
        target_id=snapshot_meta["backup_id"],
        status="SUCCESS" if snapshot_meta["test_restore_passed"] else "FAILED",
        metadata_json=f'{{"filename": "{snapshot_meta["filename"]}", "sha256": "{snapshot_meta["sha256_checksum"][:16]}..."}}'
    )
    db.add(audit)
    await db.commit()

    return snapshot_meta

# ----------------- Part 4 Disputes, Refunds & Corporate (Features 89, 94, 95, 100) -----------------
class ResolveDisputePayload(BaseModel):
    resolution: str  # APPROVE_REFUND or REJECT
    resolution_notes: str
    refund_amount_cents: Optional[int] = None

@router.get("/disputes")
async def list_all_disputes(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import FareDispute
    stmt = select(FareDispute).order_by(desc(FareDispute.created_at))
    res = await db.execute(stmt)
    disputes = res.scalars().all()
    return [
        {
            "id": d.id,
            "ride_id": d.ride_id,
            "customer_id": d.customer_id,
            "dispute_reason": d.dispute_reason,
            "claimed_amount_rupees": round(d.claimed_amount_cents / 100, 2),
            "customer_comment": d.customer_comment,
            "status": d.status,
            "admin_resolution_notes": d.admin_resolution_notes,
            "created_at": d.created_at.isoformat()
        }
        for d in disputes
    ]

@router.post("/disputes/{dispute_id}/resolve")
async def resolve_fare_dispute(
    dispute_id: str,
    payload: ResolveDisputePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.settlement_advanced_service import SettlementAdvancedService
    service = SettlementAdvancedService(db)
    return await service.admin_resolve_dispute(
        dispute_id=dispute_id,
        admin_id=admin.id,
        resolution=payload.resolution,
        resolution_notes=payload.resolution_notes,
        refund_amount_cents=payload.refund_amount_cents
    )

@router.get("/refunds")
async def list_all_refunds(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import PaymentRefund
    stmt = select(PaymentRefund).order_by(desc(PaymentRefund.created_at))
    res = await db.execute(stmt)
    refunds = res.scalars().all()
    return [
        {
            "id": r.id,
            "payment_id": r.payment_id,
            "ride_id": r.ride_id,
            "customer_id": r.customer_id,
            "amount_rupees": round(r.amount_cents / 100, 2),
            "is_partial": r.is_partial,
            "status": r.status,
            "arn_reference": r.arn_reference,
            "reason": r.reason,
            "created_at": r.created_at.isoformat()
        }
        for r in refunds
    ]

@router.get("/corporate-billings")
async def list_corporate_billings(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import Ride
    stmt = select(Ride).where(Ride.payment_method == "CORPORATE_BILLING").order_by(desc(Ride.requested_at))
    res = await db.execute(stmt)
    rides = res.scalars().all()
    return [
        {
            "ride_id": r.id,
            "cost_center": r.business_cost_center or "CC-CORP-EXEC",
            "project_code": r.business_project_code or "PRJ-GLOBAL",
            "tax_id": r.business_tax_id or "27AAACG1234F1Z8",
            "billing_ref": r.corporate_billing_ref or f"CORP-{r.id[:8].upper()}",
            "amount_rupees": round((r.final_fare_cents or r.estimated_fare_cents) / 100, 2),
            "passenger_name": r.passenger_name or "Executive Passenger",
            "date": r.requested_at.isoformat()
        }
        for r in rides
    ]

class AdminCorporateDecisionPayload(BaseModel):
    reason: Optional[str] = None

class AdminCorporateInvoicePayload(BaseModel):
    corporate_id: str
    billing_period: str

@router.get("/corporate/accounts")
async def admin_list_corporate_accounts(
    status_filter: Optional[str] = None,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import CorporateAccount
    stmt = select(CorporateAccount)
    if status_filter:
        stmt = stmt.where(CorporateAccount.status == status_filter.upper())
    stmt = stmt.order_by(desc(CorporateAccount.created_at))
    res = await db.execute(stmt)
    accounts = res.scalars().all()
    return [
        {
            "id": a.id,
            "company_name": a.company_name,
            "trade_name": a.trade_name,
            "tax_id": a.tax_id,
            "pan": a.pan,
            "billing_email": a.billing_email,
            "billing_contact_name": a.billing_contact_name,
            "billing_contact_phone": a.billing_contact_phone,
            "status": a.status,
            "credit_limit_rupees": round((a.credit_limit_cents or 0) / 100, 2),
            "balance_due_rupees": round((a.balance_due_cents or 0) / 100, 2),
            "created_at": a.created_at.isoformat() if a.created_at else None
        }
        for a in accounts
    ]

@router.get("/corporate/accounts/{account_id}")
async def admin_get_corporate_account(
    account_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.corporate_billing_service import CorporateBillingService
    service = CorporateBillingService(db)
    return await service.get_account_details(account_id, admin.id)

@router.post("/corporate/accounts/{account_id}/approve")
async def admin_approve_corporate_account(
    account_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import CorporateAccount
    stmt = select(CorporateAccount).where(CorporateAccount.id == account_id)
    corp = (await db.execute(stmt)).scalar_one_or_none()
    if not corp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Corporate account not found.")

    corp.status = "APPROVED"
    corp.rejection_reason = None
    corp.approved_by = admin.id
    corp.approved_at = datetime.now(timezone.utc)
    corp.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return {"message": f"Corporate account '{corp.company_name}' approved successfully.", "status": "APPROVED"}

@router.post("/corporate/accounts/{account_id}/reject")
async def admin_reject_corporate_account(
    account_id: str,
    payload: AdminCorporateDecisionPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import CorporateAccount
    stmt = select(CorporateAccount).where(CorporateAccount.id == account_id)
    corp = (await db.execute(stmt)).scalar_one_or_none()
    if not corp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Corporate account not found.")

    corp.status = "REJECTED"
    corp.rejection_reason = payload.reason or "Statutory verification failed or incomplete documentation."
    corp.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return {"message": f"Corporate account '{corp.company_name}' rejected.", "status": "REJECTED", "reason": corp.rejection_reason}

@router.post("/corporate/accounts/{account_id}/suspend")
async def admin_suspend_corporate_account(
    account_id: str,
    payload: AdminCorporateDecisionPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import CorporateAccount
    stmt = select(CorporateAccount).where(CorporateAccount.id == account_id)
    corp = (await db.execute(stmt)).scalar_one_or_none()
    if not corp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Corporate account not found.")

    corp.status = "SUSPENDED"
    corp.suspension_reason = payload.reason or "Account suspended by platform administration."
    corp.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return {"message": f"Corporate account '{corp.company_name}' suspended.", "status": "SUSPENDED"}

@router.post("/corporate/accounts/{account_id}/reactivate")
async def admin_reactivate_corporate_account(
    account_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import CorporateAccount
    stmt = select(CorporateAccount).where(CorporateAccount.id == account_id)
    corp = (await db.execute(stmt)).scalar_one_or_none()
    if not corp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Corporate account not found.")

    corp.status = "APPROVED"
    corp.suspension_reason = None
    corp.updated_at = datetime.now(timezone.utc)
    await db.commit()
    return {"message": f"Corporate account '{corp.company_name}' reactivated.", "status": "APPROVED"}

@router.post("/corporate/invoices/generate")
async def admin_generate_corporate_invoice(
    payload: AdminCorporateInvoicePayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.corporate_billing_service import CorporateBillingService
    service = CorporateBillingService(db)
    return await service.generate_consolidated_invoice(
        corporate_id=payload.corporate_id,
        billing_period=payload.billing_period
    )

class AdminInvitationPayload(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=128)
    email: str = Field(..., min_length=5, max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone_number: str = Field(..., min_length=10, max_length=20)


@router.post("/admin-invitations", status_code=201)
async def create_admin_invitation(
    payload: AdminInvitationPayload,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    """Only a Super Administrator may invite a least-privilege KYC reviewer."""
    assigned = (await db.execute(select(AdminRole).join(AdminUserRole, AdminUserRole.role_id == AdminRole.id).where(AdminUserRole.user_id == admin.id))).scalars().all()
    if not any(role.is_superuser for role in assigned):
        raise HTTPException(status_code=403, detail="Only a Super Administrator can invite administrators.")

    email = payload.email.strip().lower()
    phone = payload.phone_number.strip()
    digits = "".join(ch for ch in phone if ch in "0123456789")
    if len(digits) == 10:
        phone = "+91" + digits
    elif len(digits) == 12 and digits.startswith("91"):
        phone = "+" + digits
    elif not phone.startswith("+") or len(digits) < 10:
        raise HTTPException(status_code=422, detail="Provide a valid phone number in E.164 or 10-digit format.")

    existing = (await db.execute(
        select(User).where(
            (func.lower(User.email) == email)
            | (User.phone_number == phone)
            | (User.phone_number.endswith(digits[-10:]))
        ).limit(1)
    )).scalars().first()
    if existing:
        raise HTTPException(status_code=409, detail="An account already exists for this email or phone number.")
    role = (await db.execute(select(AdminRole).where(AdminRole.name == "KYC Reviewer", AdminRole.is_superuser.is_(False)))).scalar_one_or_none()
    if not role:
        raise HTTPException(status_code=503, detail="KYC Reviewer role is not provisioned. Apply the admin RBAC migration first.")

    import secrets
    from datetime import timedelta
    from backend.infrastructure.security.crypto import hash_secret
    user = User(phone_number=phone, email=email, full_name=payload.full_name.strip(), role="admin", is_active=False, is_verified=False, email_verified=False, password_hash=None, mfa_enabled=False)
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="An account already exists for this email or phone number.") from exc
    db.add(AdminUserRole(user_id=user.id, role_id=role.id, assigned_by=admin.id))
    raw_token = secrets.token_urlsafe(32)
    invitation = AdminInvitation(id=str(uuid.uuid4()), user_id=user.id, token_hash=hash_secret(raw_token), expires_at=datetime.now(timezone.utc) + timedelta(hours=24), created_by=admin.id)
    db.add(invitation)
    db.add(AuditLog(actor_id=admin.id, actor_role="admin", action="ADMIN_INVITATION_CREATED", target_resource="admin_invitations", target_id=invitation.id, status="SUCCESS", ip_address=request.client.host if request.client else None, user_agent=request.headers.get("user-agent"), metadata_json=json.dumps({"email": email, "role": role.name, "expires_in_hours": 24})))
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="An administrator invitation already exists for this account.") from exc
    return {"invitation_token": raw_token, "expires_in_seconds": 86400, "email": email, "role": role.name, "message": "Share this one-time token with the invitee through a verified private channel. The token is not emailed or logged and is shown only once. The invitee must set a password and then enroll administrator MFA before console access."}


@router.get("/roles")
async def list_admin_roles(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import AdminRole
    stmt = select(AdminRole).order_by(AdminRole.name)
    res = await db.execute(stmt)
    roles = res.scalars().all()
    return [
        {
            "id": r.id,
            "name": r.name,
            "description": r.description,
            "is_superuser": r.is_superuser,
            "created_at": r.created_at.isoformat() if r.created_at else None
        }
        for r in roles
    ]

@router.get("/permissions")
async def list_admin_permissions(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.domain.models import AdminPermission
    stmt = select(AdminPermission).order_by(AdminPermission.category, AdminPermission.permission_key)
    res = await db.execute(stmt)
    perms = res.scalars().all()
    return [
        {
            "id": p.id,
            "permission_key": p.permission_key,
            "description": p.description,
            "category": p.category
        }
        for p in perms
    ]


# --- In-Cabin Audio Safety Recording Admin Governance ---

class AdminAudioPlaybackRequest(BaseModel):
    segment_id: str
    justification_reason: str = Field(..., min_length=10)


@router.get("/audio-recordings")
async def admin_list_audio_recordings(
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.audio_recording_service import AudioRecordingService
    service = AudioRecordingService(db)
    return await service.admin_list_sessions(status_filter=status, limit=limit, offset=offset)


@router.get("/audio-recordings/{session_id}")
async def admin_get_audio_recording_details(
    session_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.audio_recording_service import AudioRecordingService
    service = AudioRecordingService(db)
    return await service.admin_get_session_details(session_id=session_id, admin_user=admin)


@router.post("/audio-recordings/{session_id}/playback")
async def admin_authorize_audio_playback(
    session_id: str,
    payload: AdminAudioPlaybackRequest,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.audio_recording_service import AudioRecordingService
    service = AudioRecordingService(db)
    return await service.admin_authorize_segment_playback(
        session_id=session_id,
        segment_id=payload.segment_id,
        admin_user=admin,
        justification_reason=payload.justification_reason
    )


@router.post("/audio-recordings/purge")
async def admin_purge_expired_audio(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db)
):
    from backend.application.services.audio_recording_service import AudioRecordingService
    service = AudioRecordingService(db)
    return await service.purge_expired_recordings()


# --- Financial Operations: Payments Search, Refunds, Webhooks & Reconciliation ---

class AdminInitiateRefundPayload(BaseModel):
    amount_cents: int = Field(..., gt=0)
    reason: str = Field(..., min_length=5, max_length=255)
    is_partial: bool = True
    idempotency_key: Optional[str] = Field(None, min_length=8, max_length=128)


class AdminReviewRefundPayload(BaseModel):
    approve: bool
    reason: str = Field(..., min_length=10, max_length=500)


class AdminResolveAnomalyPayload(BaseModel):
    resolution_notes: str = Field(..., min_length=5, max_length=500)


@router.get("/customers/{customer_id}/wallet")
async def admin_get_customer_wallet(
    customer_id: str,
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db),
):
    """Read the persisted customer wallet without creating or changing financial records."""
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).customer_wallet_overview(
        admin_id=admin.id,
        user_id=customer_id,
    )


@router.get("/customers/{customer_id}/wallet/transactions")
async def admin_get_customer_wallet_transactions(
    customer_id: str,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: User = Depends(get_admin_actor),
    db: AsyncSession = Depends(get_db),
):
    """Return a paginated, read-only view of immutable customer wallet ledger entries."""
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).customer_wallet_transactions(
        admin_id=admin.id,
        user_id=customer_id,
        limit=limit,
        offset=offset,
    )


@router.get("/payments")
async def admin_list_payments(
    q: Optional[str] = None,
    status_filter: Optional[str] = None,
    purpose: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).search_payments(
        query=q,
        status_filter=status_filter,
        purpose_filter=purpose,
        limit=limit,
    )


@router.post("/payments/{payment_id}/refund")
async def admin_initiate_refund(
    payment_id: str,
    payload: AdminInitiateRefundPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.settlement_advanced_service import SettlementAdvancedService
    result = await SettlementAdvancedService(db).create_refund(
        payment_id=payment_id,
        amount_cents=payload.amount_cents,
        reason=payload.reason,
        is_partial=payload.is_partial,
        idempotency_key=payload.idempotency_key,
        allow_debt_clawback=True,
        actor_admin_id=admin.id,
    )
    db.add(
        AdministrativeAuditLog(
            admin_user_id=admin.id,
            action="ADMIN_REFUND_INITIATED",
            target_resource="payments",
            target_id=payment_id,
            changes_json=f'{{"amount_cents": {payload.amount_cents}, "status": "{result.get("status")}"}}',
        )
    )
    await db.commit()
    return result


@router.get("/refund-requests")
async def admin_list_refund_requests(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).refund_requests()


@router.post("/refunds/{refund_id}/review")
async def admin_review_refund(
    refund_id: str,
    payload: AdminReviewRefundPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).review_refund(
        admin_id=admin.id,
        refund_id=refund_id,
        approve=payload.approve,
        reason=payload.reason,
    )


@router.get("/webhooks")
async def admin_list_webhooks(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).webhook_inbox()


@router.post("/webhooks/{inbox_id}/replay")
async def admin_replay_webhook(
    inbox_id: str,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).replay_webhook(admin_id=admin.id, inbox_id=inbox_id)


@router.get("/reconciliation/anomalies")
async def admin_list_reconciliation_anomalies(
    status_filter: Optional[str] = None,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).list_reconciliation_anomalies(status_filter=status_filter)


@router.post("/reconciliation/anomalies/{anomaly_id}/resolve")
async def admin_resolve_reconciliation_anomaly(
    anomaly_id: str,
    payload: AdminResolveAnomalyPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_finance_support_service import AdminFinanceSupportService
    return await AdminFinanceSupportService(db).resolve_reconciliation_anomaly(
        admin_id=admin.id,
        anomaly_id=anomaly_id,
        notes=payload.resolution_notes,
    )


@router.post("/reconciliation/run")
async def admin_run_reconciliation(
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.payment_reconciliation_service import PaymentReconciliationService
    lost = await PaymentReconciliationService.reconcile_lost_orders()
    await PaymentReconciliationService.reconcile_pending_payments()
    refunds = await PaymentReconciliationService.reconcile_pending_refunds()
    liabilities = await PaymentReconciliationService.reconcile_refund_liabilities()
    db.add(
        AdministrativeAuditLog(
            admin_user_id=admin.id,
            action="RECONCILIATION_TRIGGERED",
            target_resource="payments",
            target_id="batch",
            changes_json='{"source": "admin_console"}',
        )
    )
    await db.commit()
    return {
        "status": "COMPLETED",
        "lost_orders": lost,
        "refunds": refunds,
        "liabilities": liabilities,
    }





# --- Customer KYC: restricted manual review and audited document access ---

class AdminCustomerKycReviewPayload(BaseModel):
    approved: bool
    reason: Optional[str] = Field(None, max_length=500)


@router.get("/customer-kyc/documents")
async def admin_list_customer_kyc_documents(
    status_filter: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    allowed_statuses = {"PENDING_REVIEW", "APPROVED", "REJECTED", "WITHDRAWN"}
    normalized_status = status_filter.strip().upper() if status_filter else None
    if normalized_status and normalized_status not in allowed_statuses:
        raise HTTPException(status_code=400, detail="Invalid customer KYC status filter.")

    stmt = (
        select(CustomerKycDocument, User)
        .join(User, User.id == CustomerKycDocument.user_id)
        .order_by(desc(CustomerKycDocument.submitted_at))
        .limit(limit)
        .offset(offset)
    )
    if normalized_status:
        stmt = stmt.where(CustomerKycDocument.status == normalized_status)
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": document.id,
            "customer_id": customer.id,
            "customer_name": customer.full_name,
            "customer_phone": customer.phone_number,
            "customer_email": customer.email,
            "document_type": document.document_type,
            "status": document.status,
            "submitted_at": document.submitted_at.isoformat() if document.submitted_at else None,
            "reviewed_at": document.reviewed_at.isoformat() if document.reviewed_at else None,
            "review_notes": document.review_notes,
        }
        for document, customer in rows
    ]


@router.get("/customer-kyc/documents/{document_id}/download")
async def admin_get_customer_kyc_document_download(
    document_id: str,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    document = (
        await db.execute(select(CustomerKycDocument).where(CustomerKycDocument.id == document_id))
    ).scalar_one_or_none()
    if not document or document.status == "WITHDRAWN":
        raise HTTPException(status_code=404, detail="Customer KYC document not found.")
    from backend.integrations.storage.customer_kyc import customer_kyc_storage
    signed_url = await customer_kyc_storage.create_signed_url(document.storage_path, expires_in_seconds=60)
    db.add(
        CustomerKycAuditLog(
            document_id=document.id,
            actor_id=admin.id,
            actor_role="ADMIN",
            action="DOCUMENT_SIGNED_URL_ISSUED",
            metadata_json='{"expires_in_seconds":60}',
            ip_address=request.client.host if request.client else None,
            user_agent=(request.headers.get("user-agent") or "")[:255] or None,
        )
    )
    await db.commit()
    return {"url": signed_url, "expires_in_seconds": 60}


@router.post("/customer-kyc/documents/{document_id}/review")
async def admin_review_customer_kyc_document(
    document_id: str,
    payload: AdminCustomerKycReviewPayload,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    document = (
        await db.execute(
            select(CustomerKycDocument)
            .where(CustomerKycDocument.id == document_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not document:
        raise HTTPException(status_code=404, detail="Customer KYC document not found.")
    if document.status != "PENDING_REVIEW":
        raise HTTPException(status_code=409, detail="Only pending customer KYC documents can be reviewed.")

    reason = (payload.reason or "").strip()
    if not payload.approved and len(reason) < 5:
        raise HTTPException(status_code=422, detail="A rejection reason of at least 5 characters is required.")

    now = datetime.now(timezone.utc)
    document.status = "APPROVED" if payload.approved else "REJECTED"
    document.reviewed_by_admin_id = admin.id
    document.reviewed_at = now
    document.review_notes = reason[:500] or None
    db.add(
        CustomerKycAuditLog(
            document_id=document.id,
            actor_id=admin.id,
            actor_role="ADMIN",
            action="DOCUMENT_APPROVED" if payload.approved else "DOCUMENT_REJECTED",
            reason=reason[:500] or None,
            metadata_json='{"manual_review":true,"user_is_verified_changed":false}',
            ip_address=request.client.host if request.client else None,
            user_agent=(request.headers.get("user-agent") or "")[:255] or None,
        )
    )
    await db.commit()
    return {
        "document_id": document.id,
        "status": document.status,
        "reviewed_at": now.isoformat(),
        "message": "Customer document review saved. Account-wide verification status was not changed.",
    }



class AdminPayoutAccountVerifyPayload(BaseModel):
    verification_reference: str = Field(..., min_length=6, max_length=64)
    verification_notes: Optional[str] = Field(None, max_length=255)


class AdminPayoutAccountRejectPayload(BaseModel):
    rejection_reason: str = Field(..., min_length=6, max_length=255)


@router.get("/payout-accounts")
async def admin_list_payout_accounts(
    status_filter: Optional[str] = None,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import DriverPayoutAccount, DriverProfile
    stmt = (
        select(DriverPayoutAccount, DriverProfile, User)
        .join(DriverProfile, DriverProfile.id == DriverPayoutAccount.driver_id)
        .join(User, User.id == DriverProfile.user_id)
        .order_by(DriverPayoutAccount.created_at.desc())
        .limit(200)
    )
    if status_filter and status_filter.strip().upper() != "ALL":
        stmt = stmt.where(DriverPayoutAccount.verification_status == status_filter.strip().upper())
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": a.id,
            "driver_id": a.driver_id,
            "driver_name": u.full_name,
            "driver_email": u.email,
            "account_type": a.account_type,
            "bank_name": a.bank_name,
            "account_number_mask": a.account_number_mask,
            "ifsc_code": a.ifsc_code,
            "upi_vpa": a.account_number_mask if a.account_type == "UPI" else None,
            "beneficiary_name": a.beneficiary_name,
            "verification_status": a.verification_status,
            "verification_method": a.verification_method,
            "verified_by": a.verified_by,
            "verified_at": a.verified_at.isoformat() if a.verified_at else None,
            "verification_notes": a.verification_notes,
            "rejection_reason": a.rejection_reason,
            "is_primary": a.is_primary,
            "verification_reference": a.penny_drop_reference,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a, _driver, u in rows
    ]


@router.post("/payout-accounts/{account_id}/verify")
async def admin_verify_payout_account(
    account_id: str,
    payload: AdminPayoutAccountVerifyPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_advanced_service import AdminAdvancedService
    account = await AdminAdvancedService.verify_payout_account(
        session=db,
        account_id=account_id,
        admin_user_id=admin.id,
        verification_reference=payload.verification_reference,
        verification_notes=payload.verification_notes,
    )
    await db.commit()
    return {
        "id": account.id,
        "driver_id": account.driver_id,
        "verification_status": account.verification_status,
        "verification_method": account.verification_method,
        "verified_by": account.verified_by,
        "verified_at": account.verified_at.isoformat() if account.verified_at else None,
        "verification_notes": account.verification_notes,
        "is_primary": account.is_primary,
        "verification_reference": account.penny_drop_reference,
    }


@router.post("/payout-accounts/{account_id}/reject")
async def admin_reject_payout_account(
    account_id: str,
    payload: AdminPayoutAccountRejectPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.application.services.admin_advanced_service import AdminAdvancedService
    account = await AdminAdvancedService.reject_payout_account(
        session=db,
        account_id=account_id,
        admin_user_id=admin.id,
        rejection_reason=payload.rejection_reason,
    )
    await db.commit()
    return {
        "id": account.id,
        "driver_id": account.driver_id,
        "verification_status": account.verification_status,
        "verification_method": account.verification_method,
        "verified_by": account.verified_by,
        "verified_at": account.verified_at.isoformat() if account.verified_at else None,
        "is_primary": account.is_primary,
        "rejection_reason": account.rejection_reason,
    }


@router.get("/service-area-requests")
async def list_driver_service_area_requests(
    status_filter: str = Query("PENDING", alias="status", pattern="^(PENDING|APPROVED|REJECTED|ALL)$"),
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import DriverServiceAreaRequest
    stmt = (
        select(DriverServiceAreaRequest, DriverProfile, User)
        .join(DriverProfile, DriverProfile.id == DriverServiceAreaRequest.driver_id)
        .join(User, User.id == DriverProfile.user_id)
        .order_by(DriverServiceAreaRequest.created_at.desc())
        .limit(200)
    )
    if status_filter != "ALL":
        stmt = stmt.where(DriverServiceAreaRequest.status == status_filter)
    rows = (await db.execute(stmt)).all()
    return [
        {
            "request_id": request.id,
            "driver_id": driver.id,
            "driver_name": driver_user.full_name,
            "driver_phone": driver_user.phone_number,
            "driver_approval_status": driver.approval_status,
            "state_name": request.state_name,
            "district_name": request.district_name,
            "locality_name": request.locality_name,
            "postal_code": request.postal_code,
            "latitude": request.latitude,
            "longitude": request.longitude,
            "status": request.status,
            "service_area_id": request.service_area_id,
            "admin_response": request.admin_response,
            "created_at": request.created_at.isoformat(),
        }
        for request, driver, driver_user in rows
    ]


@router.post("/service-area-requests/{request_id}/approve")
async def approve_driver_service_area_request(
    request_id: str,
    payload: DriverServiceAreaRequestApprovalPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import (
        DriverServiceAreaRequest, DriverServiceAreaAssignment, GeofenceZone, GeofenceZoneAudit,
    )
    from backend.application.services.service_area_service import ServiceAreaService

    request = (await db.execute(
        select(DriverServiceAreaRequest)
        .where(DriverServiceAreaRequest.id == request_id)
        .with_for_update()
    )).scalar_one_or_none()
    if not request:
        raise HTTPException(status_code=404, detail="Service-area request not found.")
    if request.status != "PENDING":
        raise HTTPException(status_code=409, detail=f"Request is already {request.status}.")

    driver = await db.get(DriverProfile, request.driver_id)
    if not driver or driver.approval_status != "APPROVED":
        raise HTTPException(status_code=409, detail="Driver must complete onboarding and be approved before area assignment.")
    driver_user = await db.get(User, driver.user_id)
    if not driver_user or not driver_user.is_active:
        raise HTTPException(status_code=409, detail="Inactive driver accounts cannot be assigned to an operating area.")

    zone = await db.get(GeofenceZone, payload.service_area_id)
    if (
        not zone
        or not zone.is_active
        or zone.zone_type != "SERVICE_AREA"
        or str(zone.workflow_status or "").strip().upper() != "ACTIVE"
    ):
        raise HTTPException(
            status_code=409,
            detail="Select an approved ACTIVE SERVICE_AREA polygon. Draft, review-pending, or inactive boundaries cannot authorize drivers.",
        )
    if not zone.city_code or not zone.city_code.strip():
        raise HTTPException(status_code=409, detail="The selected service area has no city code; configure it before approval.")

    now = datetime.now(timezone.utc)
    from backend.domain.models import MultiCityOperatingConfig
    district_code = (await db.execute(
        select(MultiCityOperatingConfig.district_code).where(
            func.upper(MultiCityOperatingConfig.city_code) == str(zone.city_code).strip().upper(),
            MultiCityOperatingConfig.is_active.is_(True),
        ).limit(1)
    )).scalar_one_or_none()
    tariff_scope = or_(
        FareRule.service_area_id == zone.id,
        and_(
            FareRule.service_area_id.is_(None),
            FareRule.city_code == zone.city_code,
        ),
        and_(
            FareRule.service_area_id.is_(None),
            FareRule.city_code.is_(None),
            func.upper(FareRule.district_code) == str(district_code).strip().upper(),
        ) if district_code else False,
        and_(
            FareRule.service_area_id.is_(None),
            FareRule.city_code.is_(None),
            FareRule.district_code.is_(None),
        ),
    )
    active_tariff_id = (await db.execute(
        select(FareRule.id)
        .join(VehicleCategory, VehicleCategory.id == FareRule.category_id)
        .join(Vehicle, Vehicle.category_id == VehicleCategory.id)
        .join(DriverVehicleAssignment, DriverVehicleAssignment.vehicle_id == Vehicle.id)
        .where(
            DriverVehicleAssignment.driver_id == driver.id,
            DriverVehicleAssignment.is_active.is_(True),
            Vehicle.is_active.is_(True),
            tariff_scope,
            FareRule.is_active.is_(True),
            FareRule.workflow_status.in_(["ACTIVE", "APPROVED"]),
            FareRule.effective_from <= now,
            or_(FareRule.effective_until.is_(None), FareRule.effective_until > now),
            VehicleCategory.is_active.is_(True),
        )
        .limit(1)
    )).scalar_one_or_none()
    if not active_tariff_id:
        raise HTTPException(
            status_code=409,
            detail=(
                "No active fare tariff matches this driver's assigned vehicle category "
                f"for service area '{zone.name}', city '{zone.city_code}', or district '{district_code or 'unmapped'}'. "
                "Configure an area override, city override, district default, or explicit universal tariff before enabling service."
            ),
        )

    resolved_area = await ServiceAreaService(db).resolve_point(
        request.latitude, request.longitude
    )
    if resolved_area.id != zone.id:
        raise HTTPException(status_code=409, detail="The submitted coordinates resolve to a different operational service area.")

    assignment = (await db.execute(
        select(DriverServiceAreaAssignment)
        .where(
            DriverServiceAreaAssignment.driver_id == driver.id,
            DriverServiceAreaAssignment.service_area_id == zone.id,
        )
        .with_for_update()
    )).scalar_one_or_none()
    if assignment is None:
        assignment = DriverServiceAreaAssignment(
            driver_id=driver.id,
            service_area_id=zone.id,
            is_active=True,
            assigned_by_user_id=admin.id,
        )
        db.add(assignment)
    else:
        assignment.is_active = True
        assignment.revoked_at = None
        assignment.assigned_by_user_id = admin.id

    request.status = "APPROVED"
    request.service_area_id = zone.id
    request.admin_response = "Approved and assigned to the configured operational service area."
    request.reviewed_by_user_id = admin.id
    request.reviewed_at = datetime.now(timezone.utc)
    db.add(GeofenceZoneAudit(
        zone_id=zone.id,
        admin_user_id=admin.id,
        action="AREA_REQ_APPROVED",
        new_state_json=json.dumps({"request_id": request.id, "driver_id": driver.id}),
    ))
    await db.commit()
    return {
        "request_id": request.id,
        "driver_id": driver.id,
        "service_area_id": zone.id,
        "status": request.status,
        "message": "Driver assigned to the configured service area.",
    }


@router.post("/service-area-requests/{request_id}/reject")
async def reject_driver_service_area_request(
    request_id: str,
    payload: DriverServiceAreaRequestRejectionPayload,
    admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
):
    from backend.domain.models import DriverServiceAreaRequest, GeofenceZoneAudit

    request = (await db.execute(
        select(DriverServiceAreaRequest)
        .where(DriverServiceAreaRequest.id == request_id)
        .with_for_update()
    )).scalar_one_or_none()
    if not request:
        raise HTTPException(status_code=404, detail="Service-area request not found.")
    if request.status != "PENDING":
        raise HTTPException(status_code=409, detail=f"Request is already {request.status}.")

    request.status = "REJECTED"
    request.admin_response = payload.reason.strip()
    request.reviewed_by_user_id = admin.id
    request.reviewed_at = datetime.now(timezone.utc)
    db.add(GeofenceZoneAudit(
        admin_user_id=admin.id,
        action="AREA_REQ_REJECTED",
        new_state_json=json.dumps({"request_id": request.id, "driver_id": request.driver_id, "reason": request.admin_response}),
    ))
    await db.commit()
    return {"request_id": request.id, "status": request.status, "admin_response": request.admin_response}

