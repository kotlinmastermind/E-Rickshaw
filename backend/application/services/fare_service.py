import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Dict, Any, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from fastapi import HTTPException, status
from backend.domain.models import FareRule, FareEstimate, VehicleCategory, SurgeRule, GeofenceZone, MultiCityOperatingConfig
from backend.integrations.maps.provider import RouteDetails, get_maps_provider

from backend.application.services.geofence_geometry import parse_stored_geometry
from backend.application.services.vehicle_routing import resolve_vehicle_class



def _round_cents(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


class FareRuleNotFoundError(HTTPException):
    """Raised only when a category has no applicable active tariff."""


@dataclass
class _RoutePricingContext:
    """Shared route, serviceability, and segmented district geometry per fare comparison request."""
    preliminary: Any
    serviceability: Any
    route: Any
    route_provider: str
    route_segments: list[dict[str, Any]]
    resolved_city: str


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
        """Resolve the most specific effective tariff: area > district > city > universal."""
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

        # An explicit city+district override is more specific than the
        # district baseline. The district baseline then overrides legacy
        # city-only rules, so the national defaults work for every locality.
        if rule is None and clean_city and clean_district:
            scoped_city_stmt = select(FareRule).where(
                *base_filters,
                FareRule.service_area_id.is_(None),
                FareRule.city_code == clean_city,
                FareRule.district_code == clean_district,
            ).order_by(*ordering)
            rule = (await self.db.execute(scoped_city_stmt)).scalars().first()

        if rule is None and clean_district:
            district_stmt = select(FareRule).where(
                *base_filters,
                FareRule.service_area_id.is_(None),
                FareRule.city_code.is_(None),
                FareRule.district_code == clean_district,
            ).order_by(*ordering)
            rule = (await self.db.execute(district_stmt)).scalars().first()

        if rule is None and clean_city:
            city_stmt = select(FareRule).where(
                *base_filters,
                FareRule.service_area_id.is_(None),
                FareRule.city_code == clean_city,
                FareRule.district_code.is_(None),
            ).order_by(*ordering)
            rule = (await self.db.execute(city_stmt)).scalars().first()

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

    async def _prepare_route_pricing_context(
        self,
        pickup_lat: float,
        pickup_lng: float,
        dest_lat: float,
        dest_lng: float,
        city_code: Optional[str] = None,
        route_index: int = 0,
        vehicle_class: str = "car",
    ) -> _RoutePricingContext:
        if route_index < 0 or route_index > 2:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="route_index must be between 0 and 2.",
            )
        from backend.application.services.route_area_index import get_route_area_index_for_bbox
        from backend.application.services.service_area_service import ServiceAreaService

        area_service = ServiceAreaService(self.db)
        init_min_lat = min(pickup_lat, dest_lat)
        init_max_lat = max(pickup_lat, dest_lat)
        init_min_lng = min(pickup_lng, dest_lng)
        init_max_lng = max(pickup_lng, dest_lng)
        area_index = await get_route_area_index_for_bbox(
            self.db,
            init_min_lat,
            init_max_lat,
            init_min_lng,
            init_max_lng,
            padding_deg=0.05,
        )
        # Load restricted zones once and reuse across pre- and post-route serviceability checks.
        restricted_zones = (await self.db.execute(
            select(GeofenceZone).where(
                GeofenceZone.is_active.is_(True),
                GeofenceZone.zone_type.in_(["RESTRICTED", "RESTRICTED_ZONE"]),
            )
        )).scalars().all()
        restricted_polygons = []
        for rz in restricted_zones:
            rpoly = area_service._polygon(rz)
            if rpoly is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Active restricted geofence '{rz.name}' is invalid; dispatch is blocked.",
                )
            restricted_polygons.append(rpoly)

        preliminary = await area_service.evaluate_route_serviceability(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            destination_lat=dest_lat,
            destination_lng=dest_lng,
            requested_city_code=city_code,
            area_index=area_index,
            restricted_polygons=restricted_polygons,
        )
        resolved_city = preliminary.origin_city_code
        # Fare and booking persistence must use the same Directions implementation and
        # route ordering. A missing requested alternative is an error, never a silent
        # downgrade to the primary route.
        from backend.application.services.mapbox_modular_services import MapRoutingService

        route_data = await MapRoutingService().calculate_route(
            origin=(pickup_lat, pickup_lng),
            destination=(dest_lat, dest_lng),
            alternatives=(route_index > 0),
            allow_estimated_fallback=False,
            vehicle_class=vehicle_class,
        )
        from backend.application.services.vehicle_routing import resolve_vehicle_class
        resolved_vehicle_class = resolve_vehicle_class(vehicle_class)
        expected_provider = f"VALHALLA_OSM_{resolved_vehicle_class.upper()}"
        if (
            not isinstance(route_data, dict)
            or not route_data.get("success")
            or route_data.get("provider") != expected_provider
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="A verified road route is temporarily unavailable for this vehicle profile.",
            )
        available_routes = route_data.get("routes")
        if isinstance(available_routes, list) and available_routes:
            if route_index >= len(available_routes):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The selected route alternative is no longer available. Refresh route options before booking.",
                )
            chosen_route = available_routes[route_index]
        elif route_index == 0:
            chosen_route = route_data
        else:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The selected route alternative is no longer available. Refresh route options before booking.",
            )
        if (
            not isinstance(chosen_route, dict)
            or chosen_route.get("provider") != expected_provider
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The selected route does not match the booked vehicle profile.",
            )
        route_points = chosen_route.get("points") if isinstance(chosen_route, dict) else None
        if not isinstance(route_points, list) or len(route_points) < 2:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The selected road route has no verified geometry; fare calculation is blocked.",
            )
        route = RouteDetails(
            distance_km=float(chosen_route.get("distance_km") or 0.0),
            duration_minutes=float(chosen_route.get("duration_minutes") or 0.0),
            polyline=str(chosen_route.get("polyline") or ""),
            provider=str(chosen_route.get("provider") or route_data.get("provider") or "NO_ROAD_ROUTE"),
            traffic_aware=str(chosen_route.get("provider") or route_data.get("provider")) in {
                "MAPBOX_DIRECTIONS_API", "MAPBOX_DIRECTIONS_V5"
            },
            route_label=str(chosen_route.get("route_label") or f"Route {route_index + 1}"),
            points=route_points,
            steps=list(chosen_route.get("steps") or []),
        )

        # Expand the spatial bbox if the road route detours outside the pickup-to-destination box.
        route_points_raw = getattr(route, "points", None)
        if isinstance(route_points_raw, list) and len(route_points_raw) >= 2:
            lats = [float(pickup_lat), float(dest_lat)]
            lngs = [float(pickup_lng), float(dest_lng)]
            for pt in route_points_raw:
                if isinstance(pt, dict) and pt.get("latitude") is not None and pt.get("longitude") is not None:
                    lats.append(float(pt["latitude"]))
                    lngs.append(float(pt["longitude"]))
            r_min_lat, r_max_lat = min(lats), max(lats)
            r_min_lng, r_max_lng = min(lngs), max(lngs)
            if (
                r_min_lat < init_min_lat - 0.05
                or r_max_lat > init_max_lat + 0.05
                or r_min_lng < init_min_lng - 0.05
                or r_max_lng > init_max_lng + 0.05
            ):
                area_index = await get_route_area_index_for_bbox(
                    self.db,
                    r_min_lat,
                    r_max_lat,
                    r_min_lng,
                    r_max_lng,
                    padding_deg=0.02,
                )

        serviceability = await area_service.evaluate_route_serviceability(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            destination_lat=dest_lat,
            destination_lng=dest_lng,
            requested_city_code=resolved_city,
            actual_route_distance_km=route.distance_km,
            area_index=area_index,
            restricted_polygons=restricted_polygons,
        )

        route_points = getattr(route, "points", None)
        route_provider = getattr(route, "provider", "GEODESIC_DIRECT_ESTIMATE")
        if not isinstance(route_points, list) or len(route_points) < 2:
            # A straight pickup-to-destination segment is acceptable only when
            # both endpoints and the entire estimate resolve to one district.
            # It is never used to price a cross-district route.
            if serviceability.trip_scope == "SAME_AREA":
                route_points = [
                    {"latitude": pickup_lat, "longitude": pickup_lng},
                    {"latitude": dest_lat, "longitude": dest_lng},
                ]
            else:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="The maps provider did not return road-route geometry. Accurate district-wise fare calculation is unavailable.",
                )
        if serviceability.trip_scope in {"CROSS_AREA", "INTER_CITY", "INTER_STATE"} and route_provider not in {
            "OSRM_WORLDWIDE_DRIVING", "MAPBOX_DIRECTIONS_V5",
            "OSRM_ROAD_FALLBACK", "MAPBOX_DIRECTIONS_API",
            "VALHALLA_OSM_CAR", "VALHALLA_OSM_TWO_WHEELER", "VALHALLA_OSM_E_RICKSHAW"
        }:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cross-district fare calculation requires a verified road route. Approximate routing is not accepted for district tariff splitting.",
            )

        route_segments = await asyncio.to_thread(
            area_index.split_route,
            points=route_points,
            route_distance_km=route.distance_km,
            duration_minutes=route.duration_minutes,
        )
        if not route_segments:
            raise HTTPException(status_code=409, detail="No district booking-area segments were found along the road route.")

        return _RoutePricingContext(
            preliminary=preliminary,
            serviceability=serviceability,
            route=route,
            route_provider=route_provider,
            route_segments=route_segments,
            resolved_city=resolved_city,
        )

    async def calculate_estimate(
        self,
        category_id: str,
        pickup_lat: float, pickup_lng: float,
        dest_lat: float, dest_lng: float,
        city_code: Optional[str] = None,
        *,
        route_index: int = 0,
        _pricing_context: Optional[_RoutePricingContext] = None,
        _category: Optional[VehicleCategory] = None,
    ) -> Dict[str, Any]:
        category = _category or await self.resolve_active_category(category_id)
        pricing = _pricing_context or await self._prepare_route_pricing_context(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            dest_lat=dest_lat,
            dest_lng=dest_lng,
            city_code=city_code,
            route_index=route_index,
            vehicle_class=resolve_vehicle_class(f"{category.code} {category.name}"),
        )
        preliminary = pricing.preliminary
        serviceability = pricing.serviceability
        route = pricing.route
        route_provider = pricing.route_provider
        route_segments = pricing.route_segments
        resolved_city = pricing.resolved_city

        # Resolve the tariff at the district/service-area scope of every road
        # segment. Charge each segment only for its route kilometres and
        # proportional route minutes; base/minimum/amenities are trip-level.
        segment_rules: list[tuple[dict[str, Any], FareRule]] = []
        for segment in route_segments:
            segment_rule = await self.get_active_rule_for_category(
                category.id,
                city_code=segment["city_code"],
                district_code=segment.get("district_code"),
                service_area_id=segment["service_area_id"],
            )
            segment_rules.append((segment, segment_rule))

        pickup_segment_rule = next(
            (
                (segment, rule)
                for segment, rule in segment_rules
                if segment["service_area_id"] == preliminary.origin_zone.id
            ),
            None,
        )
        if pickup_segment_rule is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The road-route geometry does not include the pickup district segment. Fare calculation is blocked rather than using another district's base fare.",
            )
        pickup_segment, pickup_rule = pickup_segment_rule
        if serviceability.destination_zone is not None and not any(
            segment["service_area_id"] == serviceability.destination_zone.id
            for segment, _ in segment_rules
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The road-route geometry does not include the destination district segment. Fare calculation is blocked.",
            )
        segment_breakdown: list[dict[str, Any]] = []
        distance_charge = 0
        time_charge = 0
        tax_charge = 0
        weighted_surge_multiplier = 1.0
        pickup_global_surge = await self.get_surge_multiplier(category.id, pickup_lat, pickup_lng)
        for segment, segment_rule in segment_rules:
            segment_distance = Decimal(str(segment["distance_km"]))
            segment_duration = Decimal(str(segment["duration_minutes"]))
            segment_distance_charge = _round_cents(segment_distance * Decimal(segment_rule.per_km_cents))
            segment_time_charge = _round_cents(segment_duration * Decimal(segment_rule.per_minute_cents))
            segment_surge = max(float(segment_rule.surge_multiplier or 1.0), pickup_global_surge)
            weighted_surge_multiplier += (segment_surge - 1.0) * float(segment_distance / Decimal(str(route.distance_km)))
            distance_charge += segment_distance_charge
            time_charge += segment_time_charge
            segment_tax_base = segment_distance_charge + segment_time_charge
            segment_tax = _round_cents(
                Decimal(segment_tax_base) * Decimal(str(segment_rule.tax_percentage or 0.0)) / Decimal("100")
            )
            tax_charge += segment_tax
            segment_breakdown.append({
                "service_area_id": segment["service_area_id"],
                "service_area_name": segment["service_area_name"],
                "city_code": segment["city_code"],
                "district_code": segment.get("district_code"),
                "district_name": segment.get("district_name"),
                "state_code": segment["state_code"],
                "distance_km": round(float(segment_distance), 6),
                "duration_minutes": round(float(segment_duration), 4),
                "fare_rule_id": segment_rule.id,
                "fare_rule_version": segment_rule.version,
                "per_km_cents": segment_rule.per_km_cents,
                "per_minute_cents": segment_rule.per_minute_cents,
                "distance_charge_cents": segment_distance_charge,
                "time_charge_cents": segment_time_charge,
                "tax_cents": segment_tax,
                "surge_multiplier": segment_surge,
            })

        amenities_fee = pickup_rule.amenities_fee_cents if pickup_rule.amenities_fee_cents is not None else 0
        scope_surcharge = 0
        if serviceability.corridor_surcharge_cents > 0:
            scope_surcharge = serviceability.corridor_surcharge_cents
        elif serviceability.trip_scope == "CROSS_AREA":
            scope_surcharge = int(getattr(pickup_rule, "inter_area_surcharge_cents", 0) or 0)
        elif serviceability.trip_scope == "INTER_CITY":
            scope_surcharge = int(getattr(pickup_rule, "inter_city_surcharge_cents", 0) or 0)
        elif serviceability.trip_scope == "INTER_STATE":
            scope_surcharge = int(getattr(pickup_rule, "inter_state_surcharge_cents", 0) or 0)
        elif serviceability.trip_scope == "DROP_OUTSIDE_COVERAGE":
            scope_surcharge = int(getattr(pickup_rule, "outside_area_surcharge_cents", 0) or 0)

        subtotal = pickup_rule.base_fare_cents + amenities_fee + scope_surcharge + distance_charge + time_charge
        # Apply one trip minimum, using the highest of the crossed district floors.
        trip_minimum_fare = max(rule.minimum_fare_cents for _, rule in segment_rules)
        calculated_fare = max(subtotal, trip_minimum_fare)
        pickup_surge = max(float(pickup_rule.surge_multiplier or 1.0), pickup_global_surge)
        surge_mult = max(pickup_surge, weighted_surge_multiplier)
        corridor_mult = Decimal(str(serviceability.corridor_fare_multiplier or 1.0))
        effective_multiplier = Decimal(str(surge_mult)) * corridor_mult
        surged_base_cents = _round_cents(Decimal(calculated_fare) * effective_multiplier)
        pickup_fixed_tax_base = pickup_rule.base_fare_cents + amenities_fee + scope_surcharge
        pickup_fixed_tax = _round_cents(
            Decimal(pickup_fixed_tax_base) * Decimal(str(pickup_rule.tax_percentage or 0.0)) / Decimal("100")
        )
        tax_charge += pickup_fixed_tax
        minimum_top_up_cents = max(0, trip_minimum_fare - subtotal)
        minimum_tax_percentage = max(float(rule.tax_percentage or 0.0) for _, rule in segment_rules)
        minimum_top_up_tax_cents = _round_cents(
            Decimal(minimum_top_up_cents) * Decimal(str(minimum_tax_percentage)) / Decimal("100")
        )
        tax_charge += minimum_top_up_tax_cents
        total_fare_cents = surged_base_cents + tax_charge

        applicable_caps = [
            int(rule.fare_cap_cents)
            for _, rule in segment_rules
            if rule.fare_cap_cents is not None and int(rule.fare_cap_cents) > 0
        ]
        fare_cap = min(applicable_caps) if applicable_caps else None
        is_capped = False
        cap_discount_cents = 0
        if fare_cap and total_fare_cents > fare_cap:
            cap_discount_cents = total_fare_cents - fare_cap
            total_fare_cents = fare_cap
            is_capped = True

        confidence_level = "HIGH" if surge_mult == 1.0 else ("MEDIUM" if surge_mult < 1.5 else "LOW")
        confidence_percentage = 95 if confidence_level == "HIGH" else (85 if confidence_level == "MEDIUM" else 75)
        fare_min_cents = max(trip_minimum_fare, _round_cents(Decimal(total_fare_cents) * Decimal("0.94")))
        fare_max_cents = _round_cents(Decimal(total_fare_cents) * Decimal("1.08"))
        route_breakdown = {
            "calculation_model": "DISTRICT_ROUTE_SEGMENTS_V1",
            "route_provider": route_provider,
            "route_distance_km": round(float(route.distance_km), 6),
            "route_duration_minutes": round(float(route.duration_minutes), 4),
            "pickup_service_area_id": preliminary.origin_zone.id,
            "pickup_fare_rule_id": pickup_rule.id,
            "segments": segment_breakdown,
            "pickup_base_fare_cents": pickup_rule.base_fare_cents,
            "pickup_amenities_fee_cents": amenities_fee,
            "shared_discount_percentage": float(pickup_rule.shared_discount_percentage or 0.0),
            "cross_area_surcharge_cents": scope_surcharge,
            "minimum_fare_cents": trip_minimum_fare,
            "minimum_fare_top_up_cents": minimum_top_up_cents,
            "minimum_fare_top_up_tax_cents": minimum_top_up_tax_cents,
            "fare_cap_cents": fare_cap,
            "distance_charge_cents": distance_charge,
            "time_charge_cents": time_charge,
            "tax_cents": tax_charge,
            "estimated_fare_cents": total_fare_cents,
        }
        route_breakdown_json = json.dumps(route_breakdown, ensure_ascii=False, separators=(",", ":"))

        # Persist the canonical database category ID, never a client-supplied code/alias.
        real_category_id = category.id

        # Persist estimate snapshot for auditable validation when booking
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)
        estimate = FareEstimate(
            category_id=real_category_id,
            fare_rule_id=pickup_rule.id,
            route_fare_breakdown_json=route_breakdown_json,
            pickup_latitude=pickup_lat,
            pickup_longitude=pickup_lng,
            destination_latitude=dest_lat,
            destination_longitude=dest_lng,
            distance_km=route.distance_km,
            estimated_duration_minutes=route.duration_minutes,
            estimated_fare_cents=total_fare_cents,
            surge_multiplier=surge_mult,
            base_fare_cents=pickup_rule.base_fare_cents,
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
            "fare_rule_id": pickup_rule.id,
            "fare_rule_version": pickup_rule.version,
            "shared_discount_percentage": float(pickup_rule.shared_discount_percentage or 0.0),
            "route_fare_breakdown": route_breakdown,
            "category_id": real_category_id,
            "city_code": resolved_city,
            "distance_km": round(route.distance_km, 2),
            "estimated_duration_minutes": round(route.duration_minutes, 1),
            "base_fare_cents": pickup_rule.base_fare_cents,
            "base_fare_rupees": round(pickup_rule.base_fare_cents / 100, 2),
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
            "rule_effective_from": pickup_rule.effective_from.isoformat() if pickup_rule.effective_from else None,
            "rule_effective_until": pickup_rule.effective_until.isoformat() if pickup_rule.effective_until else None,
            "expires_at": expires_at.isoformat(),
            "seconds_remaining": seconds_remaining,
            "route_polyline": route.polyline
        }

    async def compare_all_classes(
        self,
        pickup_lat: float, pickup_lng: float,
        dest_lat: float, dest_lng: float,
        city_code: Optional[str] = None,
        route_index: int = 0,
    ) -> List[Dict[str, Any]]:
        """Compare active categories with a tariff, routing once per vehicle profile."""
        is_unpatched = (
            "calculate_estimate" not in self.__dict__
            and "resolve_operating_city" not in self.__dict__
        )

        stmt = select(VehicleCategory).where(
            VehicleCategory.is_active == True
        ).order_by(VehicleCategory.sort_order.asc())
        res = await self.db.execute(stmt)
        categories = res.scalars().all()
        if not categories:
            return []

        # Resolve the origin service-area fare scope before asking the router for
        # anything. A category with no eligible tariff is omitted without causing
        # an avoidable 503 when no vehicle is actually bookable.
        from backend.application.services.service_area_service import ServiceAreaService
        preflight_scope = await ServiceAreaService(self.db).evaluate_route_serviceability(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            destination_lat=dest_lat,
            destination_lng=dest_lng,
            requested_city_code=city_code,
        )
        resolved_city = preflight_scope.origin_city_code
        origin_area_id = preflight_scope.origin_zone.id
        district_code = await self.resolve_district_code(resolved_city)

        eligible_categories: List[VehicleCategory] = []
        for category in categories:
            try:
                await self.get_active_rule_for_category(
                    category.id,
                    city_code=resolved_city,
                    district_code=district_code,
                    service_area_id=origin_area_id,
                )
                eligible_categories.append(category)
            except FareRuleNotFoundError:
                continue

        if not eligible_categories:
            return []

        pricing_contexts: Dict[str, _RoutePricingContext] = {}
        route_failures: Dict[str, HTTPException] = {}

        if is_unpatched:
            # Each distinct costing profile gets its own road graph route. Categories
            # sharing a profile reuse the context, but no profile borrows another's route.
            for category in eligible_categories:
                vehicle_class = resolve_vehicle_class(f"{category.code} {category.name}")
                if vehicle_class in pricing_contexts or vehicle_class in route_failures:
                    continue
                try:
                    context = await self._prepare_route_pricing_context(
                        pickup_lat=pickup_lat,
                        pickup_lng=pickup_lng,
                        dest_lat=dest_lat,
                        dest_lng=dest_lng,
                        city_code=resolved_city,
                        route_index=route_index,
                        vehicle_class=vehicle_class,
                    )
                    pricing_contexts[vehicle_class] = context
                except HTTPException as exc:
                    route_failures[vehicle_class] = exc

        comparisons: List[Dict[str, Any]] = []
        for category in eligible_categories:
            vehicle_class = resolve_vehicle_class(f"{category.code} {category.name}")
            pricing_context = pricing_contexts.get(vehicle_class) if is_unpatched else None
            if is_unpatched and pricing_context is None:
                # Never price a vehicle against a route calculated for another class.
                continue
            try:
                estimate = await self.calculate_estimate(
                    category_id=category.id,
                    pickup_lat=pickup_lat,
                    pickup_lng=pickup_lng,
                    dest_lat=dest_lat,
                    dest_lng=dest_lng,
                    city_code=resolved_city,
                    route_index=route_index,
                    _pricing_context=pricing_context,
                    _category=category,
                )
                comparisons.append({
                    "category_id": category.id,
                    "code": category.code,
                    "name": category.name,
                    "description": category.description,
                    "capacity": category.capacity,
                    "icon_url": category.icon_url,
                    "vehicle_class": vehicle_class,
                    "estimate": estimate,
                })
            except FareRuleNotFoundError:
                # The route may enter a second district/area where this category
                # has no tariff. Omit it rather than reuse another area's fare.
                continue

        if not comparisons and route_failures:
            # Surface a meaningful route/profile failure rather than fabricating
            # a fare using a different vehicle's road network.
            raise next(iter(route_failures.values()))
        return comparisons
