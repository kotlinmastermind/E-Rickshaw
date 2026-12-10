from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Dict, Any, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from fastapi import HTTPException, status
from backend.domain.models import FareRule, FareEstimate, VehicleCategory, SurgeRule, GeofenceZone, MultiCityOperatingConfig
from backend.integrations.maps.provider import get_maps_provider

from backend.application.services.geofence_geometry import parse_stored_geometry



def _round_cents(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


class FareRuleNotFoundError(HTTPException):
    """Raised only when a category has no applicable active tariff."""


class FareService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.maps_provider = get_maps_provider()

    async def resolve_operating_city(
        self,
        city_code: Optional[str],
        lat: float,
        lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> str:
        from backend.application.services.service_area_service import ServiceAreaService
        zone = await ServiceAreaService(self.db).resolve_route(
            pickup_lat=lat,
            pickup_lng=lng,
            destination_lat=dest_lat,
            destination_lng=dest_lng,
            requested_city_code=city_code,
        )
        if not zone.city_code:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The matched service area has no city code for tariff resolution. Configure its city code in Admin.",
            )
        return zone.city_code

    async def resolve_active_category(self, category_id: str) -> VehicleCategory:
        clean_category_id = str(category_id or "").strip()
        if not clean_category_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Vehicle category_id is required.",
            )
        stmt = select(VehicleCategory).where(
            or_(
                VehicleCategory.id == clean_category_id,
                VehicleCategory.code == clean_category_id.upper(),
            )
        )
        category = (await self.db.execute(stmt)).scalars().first()
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Vehicle category '{clean_category_id}' was not found.",
            )
        if not category.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Vehicle category '{category.name}' is inactive.",
            )
        return category

    async def resolve_district_code(self, city_code: Optional[str]) -> Optional[str]:
        clean_city = (city_code or "").strip().upper()
        if not clean_city:
            return None
        city_entry = (await self.db.execute(
            select(MultiCityOperatingConfig.district_code).where(
                MultiCityOperatingConfig.city_code == clean_city,
                MultiCityOperatingConfig.is_active.is_(True),
            ).limit(1)
        )).scalar_one_or_none()
        if not city_entry:
            return None
        return str(city_entry).strip().upper() or None

    async def get_active_rule_for_category(
        self,
        category_id: str,
        city_code: Optional[str] = None,
        district_code: Optional[str] = None,
        service_area_id: Optional[str] = None,
    ) -> FareRule:
        """Resolve the most specific effective tariff: area > city > district > explicit universal."""
        category = await self.resolve_active_category(category_id)
        now = datetime.now(timezone.utc)
        base_filters = [
            FareRule.category_id == category.id,
            FareRule.is_active.is_(True),
            FareRule.workflow_status.in_(["ACTIVE", "APPROVED"]),
            FareRule.effective_from <= now,
            (FareRule.effective_until.is_(None) | (FareRule.effective_until > now)),
        ]
        ordering = (FareRule.effective_from.desc(), FareRule.version.desc())
        clean_city = (city_code or "").strip().upper() or None
        clean_district = (district_code or "").strip().upper() or None
        clean_area = (service_area_id or "").strip() or None

        if clean_city and not clean_district:
            clean_district = await self.resolve_district_code(clean_city)

        rule = None
        if clean_area:
            area_stmt = select(FareRule).where(
                *base_filters,
                FareRule.service_area_id == clean_area,
                FareRule.city_code.is_(None),
                FareRule.district_code.is_(None),
            ).order_by(*ordering)
            rule = (await self.db.execute(area_stmt)).scalars().first()

        # Area rules are intentionally excluded from broader city/district fallback.
        if rule is None and clean_city:
            city_stmt = select(FareRule).where(
                *base_filters,
                FareRule.service_area_id.is_(None),
                FareRule.city_code == clean_city,
            ).order_by(*ordering)
            rule = (await self.db.execute(city_stmt)).scalars().first()

        if rule is None and clean_district:
            district_stmt = select(FareRule).where(
                *base_filters,
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                FareRule.district_code == clean_district,
            ).order_by(*ordering)
            rule = (await self.db.execute(district_stmt)).scalars().first()

        if rule is None:
            universal_stmt = select(FareRule).where(
                *base_filters,
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                FareRule.district_code.is_(None),
            ).order_by(*ordering)
            rule = (await self.db.execute(universal_stmt)).scalars().first()

        if rule is None:
            scope = f" in service area '{clean_area}'" if clean_area else ""
            if clean_city:
                scope += f" / city '{clean_city}'"
            if clean_district:
                scope += f" / district '{clean_district}'"
            raise FareRuleNotFoundError(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"No active fare rule configured for vehicle category "
                    f"'{category.code}'{scope}. Configure an applicable service-area, city, "
                    "district, or explicitly universal tariff in Admin."
                ),
            )
        return rule

    async def get_surge_multiplier(self, category_id: str, latitude: float, longitude: float) -> float:
        now = datetime.now(timezone.utc)
        rules = (await self.db.execute(select(SurgeRule).where(
            SurgeRule.is_active.is_(True), SurgeRule.starts_at <= now, SurgeRule.ends_at > now,
            or_(SurgeRule.category_id.is_(None), SurgeRule.category_id == category_id),
        ))).scalars().all()
        multiplier = 1.0
        for rule in rules:
            if rule.zone_id:
                zone = await self.db.get(GeofenceZone, rule.zone_id)
                if not zone or not zone.is_active:
                    continue
                try:
                    geometry = parse_stored_geometry(zone.coordinates_json)
                except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                    continue
                from backend.application.services.admin_advanced_service import AdminAdvancedService
                if not AdminAdvancedService.is_point_in_polygon(latitude, longitude, geometry):
                    continue
            multiplier = max(multiplier, min(float(rule.multiplier), float(rule.max_multiplier)))
        return multiplier

    async def calculate_estimate(
        self,
        category_id: str,
        pickup_lat: float, pickup_lng: float,
        dest_lat: float, dest_lng: float,
        city_code: Optional[str] = None
    ) -> Dict[str, Any]:
        from backend.application.services.service_area_service import ServiceAreaService

        area_service = ServiceAreaService(self.db)
        # Preliminary check before external Maps API call
        preliminary = await area_service.evaluate_route_serviceability(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            destination_lat=dest_lat,
            destination_lng=dest_lng,
            requested_city_code=city_code,
        )
        resolved_city = preliminary.origin_city_code
        resolved_district = await self.resolve_district_code(resolved_city)
        category = await self.resolve_active_category(category_id)
        rule = await self.get_active_rule_for_category(
            category.id,
            city_code=resolved_city,
            district_code=resolved_district,
            service_area_id=preliminary.origin_zone.id,
        )
        route = await self.maps_provider.get_route(pickup_lat, pickup_lng, dest_lat, dest_lng)

        # Re-validate with actual driving route distance against corridor/area distance caps
        serviceability = await area_service.evaluate_route_serviceability(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            destination_lat=dest_lat,
            destination_lng=dest_lng,
            requested_city_code=resolved_city,
            actual_route_distance_km=route.distance_km,
        )

        # Precise Decimal billing in minor currency units (paise/cents)
        effective_per_km = (
            Decimal(serviceability.per_km_override_cents)
            if serviceability.per_km_override_cents is not None
            else Decimal(rule.per_km_cents)
        )
        distance_charge = _round_cents(Decimal(str(route.distance_km)) * effective_per_km)
        time_charge = _round_cents(Decimal(str(route.duration_minutes)) * Decimal(rule.per_minute_cents))
        amenities_fee = rule.amenities_fee_cents if rule.amenities_fee_cents is not None else 0

        # Inter-area / inter-city / inter-state / outside-drop surcharge
        scope_surcharge = 0
        if serviceability.corridor_surcharge_cents > 0:
            scope_surcharge = serviceability.corridor_surcharge_cents
        elif serviceability.trip_scope == "CROSS_AREA":
            scope_surcharge = int(getattr(rule, "inter_area_surcharge_cents", 0) or 0)
        elif serviceability.trip_scope == "INTER_CITY":
            scope_surcharge = int(getattr(rule, "inter_city_surcharge_cents", 0) or 0)
        elif serviceability.trip_scope == "INTER_STATE":
            scope_surcharge = int(getattr(rule, "inter_state_surcharge_cents", 0) or 0)
        elif serviceability.trip_scope == "DROP_OUTSIDE_COVERAGE":
            scope_surcharge = int(getattr(rule, "outside_area_surcharge_cents", 0) or 0)

        subtotal = rule.base_fare_cents + distance_charge + time_charge + amenities_fee + scope_surcharge
        
        # Minimum fare guard, surge multiplier & corridor multiplier
        calculated_fare = max(subtotal, rule.minimum_fare_cents)
        surge_mult = max(rule.surge_multiplier or 1.0, await self.get_surge_multiplier(category.id, pickup_lat, pickup_lng))
        corridor_mult = Decimal(str(serviceability.corridor_fare_multiplier or 1.0))
        effective_multiplier = Decimal(str(surge_mult)) * corridor_mult

        tax_pct = Decimal(str(rule.tax_percentage if rule.tax_percentage is not None else 0.0))
        surged_base_cents = _round_cents(Decimal(calculated_fare) * effective_multiplier)
        tax_charge = _round_cents(Decimal(calculated_fare) * (tax_pct / Decimal("100")))
        total_fare_cents = surged_base_cents + tax_charge

        # Feature 81: Fare Cap protection
        fare_cap = getattr(rule, "fare_cap_cents", None)
        is_capped = False
        cap_discount_cents = 0
        if fare_cap and total_fare_cents > fare_cap:
            cap_discount_cents = total_fare_cents - fare_cap
            total_fare_cents = fare_cap
            is_capped = True

        # Feature 77: Confidence interval & estimate range
        confidence_level = "HIGH" if surge_mult == 1.0 else ("MEDIUM" if surge_mult < 1.5 else "LOW")
        confidence_percentage = 95 if confidence_level == "HIGH" else (85 if confidence_level == "MEDIUM" else 75)
        fare_min_cents = max(rule.minimum_fare_cents, _round_cents(Decimal(total_fare_cents) * Decimal("0.94")))
        fare_max_cents = _round_cents(Decimal(total_fare_cents) * Decimal("1.08"))

        # Persist the canonical database category ID, never a client-supplied code/alias.
        real_category_id = category.id

        # Persist estimate snapshot for auditable validation when booking
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)
        estimate = FareEstimate(
            category_id=real_category_id,
            fare_rule_id=rule.id,
            pickup_latitude=pickup_lat,
            pickup_longitude=pickup_lng,
            destination_latitude=dest_lat,
            destination_longitude=dest_lng,
            distance_km=route.distance_km,
            estimated_duration_minutes=route.duration_minutes,
            estimated_fare_cents=total_fare_cents,
            surge_multiplier=surge_mult,
            base_fare_cents=rule.base_fare_cents,
            distance_charge_cents=distance_charge,
            time_charge_cents=time_charge,
            tax_cents=tax_charge,
            amenities_fee_cents=amenities_fee,
            fare_min_cents=fare_min_cents,
            fare_max_cents=fare_max_cents,
            confidence_level=confidence_level,
            confidence_percentage=confidence_percentage,
            is_capped=is_capped,
            cap_discount_cents=cap_discount_cents,
            expires_at=expires_at
        )
        self.db.add(estimate)
        await self.db.commit()
        await self.db.refresh(estimate)

        now_utc = datetime.now(timezone.utc)
        seconds_remaining = max(0, int((expires_at - now_utc).total_seconds()))

        return {
            "estimate_id": estimate.id,
            "fare_rule_id": rule.id,
            "fare_rule_version": rule.version,
            "category_id": real_category_id,
            "city_code": resolved_city,
            "distance_km": round(route.distance_km, 2),
            "estimated_duration_minutes": round(route.duration_minutes, 1),
            "base_fare_cents": rule.base_fare_cents,
            "base_fare_rupees": round(rule.base_fare_cents / 100, 2),
            "distance_charge_cents": distance_charge,
            "distance_charge_rupees": round(distance_charge / 100, 2),
            "time_charge_cents": time_charge,
            "time_charge_rupees": round(time_charge / 100, 2),
            "tax_cents": tax_charge,
            "tax_rupees": round(tax_charge / 100, 2),
            "amenities_fee_cents": amenities_fee,
            "amenities_fee_rupees": round(amenities_fee / 100, 2),
            "surge_multiplier": surge_mult,
            "is_capped": is_capped,
            "cap_discount_cents": cap_discount_cents,
            "cap_discount_rupees": round(cap_discount_cents / 100, 2),
            "fare_min_cents": fare_min_cents,
            "fare_min_rupees": round(fare_min_cents / 100, 2),
            "fare_max_cents": fare_max_cents,
            "fare_max_rupees": round(fare_max_cents / 100, 2),
            "confidence_level": confidence_level,
            "confidence_percentage": confidence_percentage,
            "estimated_fare_cents": total_fare_cents,
            "estimated_fare_rupees": round(total_fare_cents / 100, 2),
            "currency": "INR",
            "trip_scope": serviceability.trip_scope,
            "origin_service_area_id": serviceability.origin_zone.id,
            "origin_city_code": serviceability.origin_city_code,
            "origin_state_code": serviceability.origin_state_code,
            "destination_service_area_id": serviceability.destination_zone.id if serviceability.destination_zone else None,
            "destination_city_code": serviceability.destination_city_code,
            "destination_state_code": serviceability.destination_state_code,
            "corridor_id": serviceability.corridor_id,
            "drop_off_only": serviceability.drop_off_only,
            "max_trip_distance_km": serviceability.max_trip_distance_km,
            "inter_area_surcharge_cents": scope_surcharge,
            "inter_area_surcharge_rupees": round(scope_surcharge / 100, 2),
            "rule_effective_from": rule.effective_from.isoformat() if rule.effective_from else None,
            "rule_effective_until": rule.effective_until.isoformat() if rule.effective_until else None,
            "expires_at": expires_at.isoformat(),
            "seconds_remaining": seconds_remaining,
            "route_polyline": route.polyline
        }

    async def compare_all_classes(
        self,
        pickup_lat: float, pickup_lng: float,
        dest_lat: float, dest_lng: float,
        city_code: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Feature 78: Compare fare estimates across all luxury vehicle classes."""
        resolved_city = await self.resolve_operating_city(city_code, pickup_lat, pickup_lng, dest_lat, dest_lng)
        stmt = select(VehicleCategory).where(VehicleCategory.is_active == True).order_by(VehicleCategory.sort_order.asc())
        res = await self.db.execute(stmt)
        categories = res.scalars().all()

        comparisons: List[Dict[str, Any]] = []
        for cat in categories:
            try:
                estimate = await self.calculate_estimate(
                    category_id=cat.id,
                    pickup_lat=pickup_lat,
                    pickup_lng=pickup_lng,
                    dest_lat=dest_lat,
                    dest_lng=dest_lng,
                    city_code=resolved_city
                )
                comparisons.append({
                    "category_id": cat.id,
                    "code": cat.code,
                    "name": cat.name,
                    "description": cat.description,
                    "capacity": cat.capacity,
                    "icon_url": cat.icon_url,
                    "estimate": estimate
                })
            except FareRuleNotFoundError:
                # Only an unconfigured category is omitted. Route/provider 404s and
                # every other operational failure remain visible to the caller.
                continue
        return comparisons

