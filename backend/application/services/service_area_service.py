"""Database-backed Pan-India operational service-area resolution and authorization.

GeofenceZone records with zone_type=SERVICE_AREA define operational pickup/coverage
polygons. Geographic coverage across Indian states, districts, and villages is
evaluated separately from per-area activation and cross-area / corridor policies.
"""
from dataclasses import dataclass
import json
import math
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.domain.models import (
    DriverServiceAreaAssignment,
    GeofenceZone,
    MultiCityOperatingConfig,
    ServiceAreaCorridor,
)
from backend.application.services.admin_advanced_service import AdminAdvancedService

from backend.application.services.geofence_geometry import parse_stored_geometry


# Conservative Pan-India geographic bounding envelope (incl. Ladakh & A&N Islands)
INDIA_MIN_LAT = 6.4
INDIA_MAX_LAT = 37.6
INDIA_MIN_LNG = 68.0
INDIA_MAX_LNG = 97.5


@dataclass
class RouteServiceability:
    origin_zone: GeofenceZone
    destination_zone: Optional[GeofenceZone]
    corridor: Optional[ServiceAreaCorridor]
    trip_scope: str  # SAME_AREA, CROSS_AREA, INTER_CITY, INTER_STATE, DROP_OUTSIDE_COVERAGE
    drop_off_only: bool
    origin_city_code: str
    destination_city_code: Optional[str]
    origin_state_code: Optional[str]
    destination_state_code: Optional[str]
    max_trip_distance_km: float
    straight_line_distance_km: float
    corridor_id: Optional[str] = None
    corridor_surcharge_cents: int = 0
    corridor_fare_multiplier: float = 1.0
    per_km_override_cents: Optional[int] = None


class ServiceAreaService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _polygon(zone: GeofenceZone):
        try:
            return parse_stored_geometry(zone.coordinates_json)
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            return None

    async def lock_active_service_area_for_booking(self, service_area_id: str) -> GeofenceZone:
        """Acquire a transaction-scoped FOR SHARE lock on an operational SERVICE_AREA so
        concurrent admin deactivation (FOR UPDATE) must serialize with active booking creation."""
        zone = (
            await self.db.execute(
                select(GeofenceZone)
                .where(GeofenceZone.id == service_area_id)
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            not zone
            or not zone.is_active
            or str(zone.zone_type or "").strip().upper() != "SERVICE_AREA"
            or str(getattr(zone, "workflow_status", "") or "").strip().upper() != "ACTIVE"
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Selected service area is no longer active for booking.",
            )
        return zone

    @staticmethod
    def is_within_india(latitude: float, longitude: float) -> bool:
        try:
            lat, lng = float(latitude), float(longitude)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(lat) and math.isfinite(lng)):
            return False
        return INDIA_MIN_LAT <= lat <= INDIA_MAX_LAT and INDIA_MIN_LNG <= lng <= INDIA_MAX_LNG

    @staticmethod
    def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
        r = 6371.0
        d_lat = math.radians(lat2 - lat1)
        d_lng = math.radians(lng2 - lng1)
        a = (
            math.sin(d_lat / 2.0) ** 2
            + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2.0) ** 2
        )
        return r * (2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a))))

    async def _load_city_state_map(self) -> dict[str, Optional[str]]:
        rows = (await self.db.execute(
            select(MultiCityOperatingConfig.city_code, MultiCityOperatingConfig.state_code)
        )).all()
        return {
            str(code).strip().upper(): (str(state).strip().upper() if state else None)
            for code, state in rows
            if code and str(code).strip()
        }

    @staticmethod
    def _corridor_matches(
        corridor: ServiceAreaCorridor,
        origin_zone: GeofenceZone,
        dest_zone: Optional[GeofenceZone],
        dest_is_inactive: bool,
    ) -> bool:
        if not corridor.is_active:
            return False
        if dest_is_inactive and not corridor.allow_inactive_destination:
            return False

        orig_city = (origin_zone.city_code or "").strip().upper()
        dest_city = (dest_zone.city_code or "").strip().upper() if dest_zone and dest_zone.city_code else None

        def _endpoint_matches(zone_id_cfg: Optional[str], city_cfg: Optional[str], target_zone: Optional[GeofenceZone], target_city: Optional[str]) -> bool:
            if zone_id_cfg:
                return target_zone is not None and zone_id_cfg == target_zone.id
            if city_cfg:
                return target_city is not None and city_cfg.strip().upper() == target_city
            return False

        forward = (
            _endpoint_matches(corridor.origin_zone_id, corridor.origin_city_code, origin_zone, orig_city)
            and (
                (dest_zone is None and corridor.destination_zone_id is None and not corridor.destination_city_code and corridor.allow_inactive_destination)
                or _endpoint_matches(corridor.destination_zone_id, corridor.destination_city_code, dest_zone, dest_city)
            )
        )
        if forward:
            return True
        if not corridor.is_bidirectional or dest_zone is None:
            return False
        return (
            _endpoint_matches(corridor.origin_zone_id, corridor.origin_city_code, dest_zone, dest_city)
            and _endpoint_matches(corridor.destination_zone_id, corridor.destination_city_code, origin_zone, orig_city)
        )

    async def evaluate_route_serviceability(
        self,
        pickup_lat: float,
        pickup_lng: float,
        destination_lat: float,
        destination_lng: float,
        requested_city_code: Optional[str] = None,
        lock_for_booking: bool = False,
        actual_route_distance_km: Optional[float] = None,
    ) -> RouteServiceability:
        """Evaluate Pan-India route serviceability across single, cross-area, inter-city,
        inter-state, and permitted drop-outside-coverage journeys."""
        try:
            p_lat, p_lng = float(pickup_lat), float(pickup_lng)
            d_lat, d_lng = float(destination_lat), float(destination_lng)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Valid pickup and destination coordinates are required.")

        all_service_zones = (await self.db.execute(
            select(GeofenceZone).where(
                GeofenceZone.zone_type == "SERVICE_AREA",
            ).order_by(GeofenceZone.id)
        )).scalars().all()
        active_zones = [z for z in all_service_zones if z.is_active]
        inactive_zones = [z for z in all_service_zones if not z.is_active]
        for zone in active_zones:
            if str(getattr(zone, "workflow_status", "") or "").strip().upper() != "ACTIVE":
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=(
                        f"Active service area '{zone.name}' has inconsistent approval state; "
                        "booking and dispatch are blocked until its lifecycle is reconciled."
                    ),
                )

        restricted_zones = (await self.db.execute(
            select(GeofenceZone).where(
                GeofenceZone.is_active.is_(True),
                GeofenceZone.zone_type.in_(["RESTRICTED", "RESTRICTED_ZONE"]),
            )
        )).scalars().all()
        restricted_polygons = []
        for rz in restricted_zones:
            rpoly = self._polygon(rz)
            if rpoly is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Active restricted geofence '{rz.name}' is invalid; dispatch is blocked.",
                )
            restricted_polygons.append(rpoly)

        if any(AdminAdvancedService.is_point_in_polygon(p_lat, p_lng, poly) for poly in restricted_polygons):
            raise HTTPException(status_code=400, detail="Pickup is inside an active restricted zone.")
        if any(AdminAdvancedService.is_point_in_polygon(d_lat, d_lng, poly) for poly in restricted_polygons):
            raise HTTPException(status_code=400, detail="Destination is inside an active restricted zone.")

        origin_matches: list[GeofenceZone] = []
        dest_active_matches: list[GeofenceZone] = []
        for zone in active_zones:
            polygon = self._polygon(zone)
            if polygon is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Active service area '{zone.name}' has invalid polygon data; booking and dispatch are blocked.",
                )
            if not zone.city_code or not zone.city_code.strip():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Active service area '{zone.name}' has no city code; booking and dispatch are blocked.",
                )
            if AdminAdvancedService.is_point_in_polygon(p_lat, p_lng, polygon):
                origin_matches.append(zone)
            if AdminAdvancedService.is_point_in_polygon(d_lat, d_lng, polygon):
                dest_active_matches.append(zone)

        same_configured_active_area = (
            len(origin_matches) == 1
            and len(dest_active_matches) == 1
            and origin_matches[0].id == dest_active_matches[0].id
        )
        if not same_configured_active_area and (
            not self.is_within_india(p_lat, p_lng) or not self.is_within_india(d_lat, d_lng)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Pickup and destination must be inside India operational boundaries.",
            )

        if not origin_matches:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Pickup location is outside every active operational service area. Service is not currently active at pickup.",
            )
        if len(origin_matches) > 1 or len(dest_active_matches) > 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Route endpoint falls inside overlapping active service areas. Resolve the overlapping service-area configuration before booking.",
            )

        origin_zone = origin_matches[0]
        if lock_for_booking:
            origin_zone = await self.lock_active_service_area_for_booking(origin_zone.id)

        origin_city_code = origin_zone.city_code.strip().upper()
        if requested_city_code and requested_city_code.strip().upper() != origin_city_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provided city code does not match the service area resolved from GPS coordinates.",
            )

        city_state_map = await self._load_city_state_map()
        origin_state = (
            origin_zone.state_code.strip().upper()
            if getattr(origin_zone, "state_code", None)
            else city_state_map.get(origin_city_code)
        )

        dest_active_zone = dest_active_matches[0] if dest_active_matches else None
        dest_inactive_zone: Optional[GeofenceZone] = None
        if dest_active_zone is None:
            for izone in inactive_zones:
                ipoly = self._polygon(izone)
                if ipoly and AdminAdvancedService.is_point_in_polygon(d_lat, d_lng, ipoly):
                    dest_inactive_zone = izone
                    break

        straight_km = self.haversine_km(p_lat, p_lng, d_lat, d_lng)
        check_distance_km = max(straight_km, float(actual_route_distance_km)) if actual_route_distance_km is not None else straight_km

        corridors = (await self.db.execute(
            select(ServiceAreaCorridor).where(ServiceAreaCorridor.is_active.is_(True))
        )).scalars().all()

        origin_max_dist = float(getattr(origin_zone, "max_trip_distance_km", 50.0) or 50.0)
        matched_corridor: Optional[ServiceAreaCorridor] = None
        dest_zone: Optional[GeofenceZone] = dest_active_zone
        drop_off_only = False

        if dest_active_zone is not None and dest_active_zone.id == origin_zone.id:
            trip_scope = "SAME_AREA"
            dest_city_code = origin_city_code
            dest_state = origin_state
            effective_max_dist = origin_max_dist
        elif dest_active_zone is not None:
            dest_city_code = dest_active_zone.city_code.strip().upper()
            dest_state = (
                dest_active_zone.state_code.strip().upper()
                if getattr(dest_active_zone, "state_code", None)
                else city_state_map.get(dest_city_code)
            )
            if origin_state and dest_state and origin_state != dest_state:
                trip_scope = "INTER_STATE"
            elif origin_city_code != dest_city_code:
                trip_scope = "INTER_CITY"
            else:
                trip_scope = "CROSS_AREA"

            for c in corridors:
                if self._corridor_matches(c, origin_zone, dest_active_zone, dest_is_inactive=False):
                    matched_corridor = c
                    break

            if matched_corridor is not None:
                effective_max_dist = float(matched_corridor.max_distance_km or origin_max_dist)
            else:
                allow_cross = bool(getattr(origin_zone, "allow_cross_area_trips", True))
                allow_city = bool(getattr(origin_zone, "allow_inter_city_trips", True))
                allow_state = bool(getattr(origin_zone, "allow_inter_state_trips", False))
                if not allow_cross:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Cross-area trips are disabled for the pickup service area.",
                    )
                if trip_scope == "INTER_CITY" and not allow_city:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Inter-city travel from this pickup area requires an approved cross-area corridor or inter-city policy.",
                    )
                if trip_scope == "INTER_STATE" and not allow_state:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Inter-state travel requires an explicitly approved inter-state corridor or policy.",
                    )
                effective_max_dist = origin_max_dist
        else:
            # Destination lies outside active driver coverage (either in an inactive area or unpolygoned locality)
            dest_zone = dest_inactive_zone
            dest_city_code = (
                dest_inactive_zone.city_code.strip().upper()
                if dest_inactive_zone and dest_inactive_zone.city_code
                else None
            )
            dest_state = (
                dest_inactive_zone.state_code.strip().upper()
                if dest_inactive_zone and getattr(dest_inactive_zone, "state_code", None)
                else (city_state_map.get(dest_city_code) if dest_city_code else None)
            )
            for c in corridors:
                if self._corridor_matches(c, origin_zone, dest_inactive_zone, dest_is_inactive=True):
                    matched_corridor = c
                    break

            outside_policy = str(getattr(origin_zone, "outside_destination_policy", "DENY") or "DENY").strip().upper()
            if matched_corridor is None and outside_policy != "ALLOW_DROP_ONLY":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Destination is outside active operational coverage and drop-outside-coverage is not enabled for this pickup area.",
                )
            trip_scope = "DROP_OUTSIDE_COVERAGE"
            drop_off_only = True
            outside_cap = getattr(origin_zone, "max_outside_drop_distance_km", None)
            if matched_corridor and matched_corridor.max_distance_km:
                effective_max_dist = float(matched_corridor.max_distance_km)
            elif outside_cap:
                effective_max_dist = float(outside_cap)
            else:
                effective_max_dist = origin_max_dist

        if check_distance_km > effective_max_dist:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Trip distance ({check_distance_km:.2f} km) exceeds the maximum permitted "
                    f"service limit ({effective_max_dist:.1f} km) for {trip_scope.lower().replace('_', ' ')} travel."
                ),
            )

        return RouteServiceability(
            origin_zone=origin_zone,
            destination_zone=dest_zone,
            corridor=matched_corridor,
            trip_scope=trip_scope,
            drop_off_only=drop_off_only,
            origin_city_code=origin_city_code,
            destination_city_code=dest_city_code,
            origin_state_code=origin_state,
            destination_state_code=dest_state,
            max_trip_distance_km=effective_max_dist,
            straight_line_distance_km=straight_km,
            corridor_id=matched_corridor.id if matched_corridor else None,
            corridor_surcharge_cents=int(matched_corridor.inter_area_surcharge_cents) if matched_corridor else 0,
            corridor_fare_multiplier=float(matched_corridor.fare_multiplier or 1.0) if matched_corridor else 1.0,
            per_km_override_cents=matched_corridor.per_km_override_cents if matched_corridor else None,
        )

    async def resolve_route(
        self,
        pickup_lat: float,
        pickup_lng: float,
        destination_lat: float,
        destination_lng: float,
        requested_city_code: Optional[str] = None,
        lock_for_booking: bool = False,
        actual_route_distance_km: Optional[float] = None,
    ) -> GeofenceZone:
        resolution = await self.evaluate_route_serviceability(
            pickup_lat=pickup_lat,
            pickup_lng=pickup_lng,
            destination_lat=destination_lat,
            destination_lng=destination_lng,
            requested_city_code=requested_city_code,
            lock_for_booking=lock_for_booking,
            actual_route_distance_km=actual_route_distance_km,
        )
        return resolution.origin_zone

    async def require_stop_allowed(
        self,
        serviceability: RouteServiceability,
        latitude: float,
        longitude: float,
    ) -> None:
        if not self.is_within_india(latitude, longitude):
            raise HTTPException(status_code=400, detail="Intermediate stops must stay within India.")
        restricted_zones = (await self.db.execute(
            select(GeofenceZone).where(
                GeofenceZone.is_active.is_(True),
                GeofenceZone.zone_type.in_(["RESTRICTED", "RESTRICTED_ZONE"]),
            )
        )).scalars().all()
        for rz in restricted_zones:
            rpoly = self._polygon(rz)
            if rpoly and AdminAdvancedService.is_point_in_polygon(latitude, longitude, rpoly):
                raise HTTPException(status_code=400, detail="Intermediate stop cannot fall inside an active restricted zone.")

        origin_poly = self._polygon(serviceability.origin_zone)
        if origin_poly and AdminAdvancedService.is_point_in_polygon(latitude, longitude, origin_poly):
            return
        if serviceability.destination_zone is not None:
            dest_poly = self._polygon(serviceability.destination_zone)
            if dest_poly and AdminAdvancedService.is_point_in_polygon(latitude, longitude, dest_poly):
                return
        if serviceability.drop_off_only:
            origin_geometry = self._polygon(serviceability.origin_zone)
            if origin_geometry is None:
                raise HTTPException(status_code=503, detail="Origin service-area geometry is invalid; stop validation is blocked.")
            anchor = origin_geometry.representative_point()
            dist = self.haversine_km(
                float(anchor.y),
                float(anchor.x),
                latitude,
                longitude,
            )
            if dist <= serviceability.max_trip_distance_km:
                return
        raise HTTPException(
            status_code=400,
            detail="Intermediate stops must lie within the permitted service areas or corridor limits and outside restricted zones.",
        )

    async def resolve_point(self, latitude: float, longitude: float) -> GeofenceZone:
        zones = (await self.db.execute(
            select(GeofenceZone).where(
                GeofenceZone.is_active.is_(True),
                GeofenceZone.zone_type == "SERVICE_AREA",
            ).order_by(GeofenceZone.id)
        )).scalars().all()
        matches = []
        for zone in zones:
            polygon = self._polygon(zone)
            if polygon is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Active service area '{zone.name}' has invalid polygon data; location checks are blocked.",
                )
            if not zone.city_code or not zone.city_code.strip():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail=f"Active service area '{zone.name}' has no city code; location checks are blocked.",
                )
            if AdminAdvancedService.is_point_in_polygon(latitude, longitude, polygon):
                matches.append(zone)
        if not matches:
            raise HTTPException(status_code=400, detail="Location is outside every active operational service area.")
        if len(matches) > 1:
            raise HTTPException(status_code=409, detail="Location falls inside overlapping active service areas.")
        zone = matches[0]
        if not await self.is_driver_inside(zone.id, latitude, longitude):
            raise HTTPException(status_code=400, detail="Location is inside a restricted zone or outside the active service boundary.")
        return zone

    async def require_point_in_area(self, service_area_id: str, latitude: float, longitude: float) -> None:
        if not await self.is_driver_inside(service_area_id, latitude, longitude):
            raise HTTPException(status_code=400, detail="Every pickup, destination, and intermediate stop must remain inside the ride service area and outside restricted zones.")

    async def require_driver_assignment(self, driver_id: str, service_area_id: str) -> None:
        assignment = (await self.db.execute(
            select(DriverServiceAreaAssignment.id).where(
                DriverServiceAreaAssignment.driver_id == driver_id,
                DriverServiceAreaAssignment.service_area_id == service_area_id,
                DriverServiceAreaAssignment.is_active.is_(True),
            ).limit(1)
        )).scalar_one_or_none()
        if assignment is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Driver is not authorized for this ride's operational service area.",
            )

    async def load_area_boundary(self, service_area_id: str):
        """Load one active service polygon and all active restricted polygons.

        Invalid active geometry fails closed: silently skipping a malformed
        restriction could make an otherwise blocked location dispatchable.
        """
        zone = await self.db.get(GeofenceZone, service_area_id)
        if (
            not zone
            or not zone.is_active
            or str(zone.zone_type or "").upper() != "SERVICE_AREA"
            or str(getattr(zone, "workflow_status", "") or "").strip().upper() != "ACTIVE"
        ):
            raise HTTPException(status_code=409, detail="Ride service area is missing, unapproved, or inactive; dispatch is blocked.")
        service_polygon = self._polygon(zone)
        if service_polygon is None:
            raise HTTPException(status_code=503, detail="Ride service-area polygon is invalid; dispatch is blocked.")

        restricted_zones = (await self.db.execute(
            select(GeofenceZone).where(
                GeofenceZone.is_active.is_(True),
                GeofenceZone.zone_type.in_(["RESTRICTED", "RESTRICTED_ZONE"]),
            )
        )).scalars().all()
        restricted_polygons = []
        for restricted_zone in restricted_zones:
            polygon = self._polygon(restricted_zone)
            if polygon is None:
                raise HTTPException(
                    status_code=503,
                    detail=f"Active restricted geofence '{restricted_zone.name}' is invalid; dispatch is blocked.",
                )
            restricted_polygons.append(polygon)
        return zone, service_polygon, restricted_polygons

    @staticmethod
    def location_is_inside_boundary(
        latitude: float,
        longitude: float,
        service_polygon,
        restricted_polygons,
    ) -> bool:
        try:
            lat, lng = float(latitude), float(longitude)
        except (TypeError, ValueError):
            return False
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return False
        return (
            AdminAdvancedService.is_point_in_polygon(lat, lng, service_polygon)
            and not any(
                AdminAdvancedService.is_point_in_polygon(lat, lng, polygon)
                for polygon in restricted_polygons
            )
        )

    async def is_driver_inside(self, service_area_id: str, latitude: float, longitude: float) -> bool:
        _, service_polygon, restricted_polygons = await self.load_area_boundary(service_area_id)
        return self.location_is_inside_boundary(
            latitude, longitude, service_polygon, restricted_polygons
        )

    async def require_fresh_driver_inside(self, driver_id: str, service_area_id: str) -> None:
        """Require current, fresh telemetry inside the ride area and outside restrictions."""
        from backend.application.services.live_location_service import LiveLocationService

        live_locations = LiveLocationService(db=self.db)
        if not await live_locations.is_driver_fresh(driver_id):
            raise HTTPException(
                status_code=403,
                detail="Fresh driver GPS inside the ride service area is required to accept or assign this ride.",
            )
        location = await live_locations.get_driver_live_location(driver_id)
        if (
            not location
            or location.get("latitude") is None
            or location.get("longitude") is None
            or not await self.is_driver_inside(
                service_area_id, location.get("latitude"), location.get("longitude")
            )
        ):
            raise HTTPException(
                status_code=403,
                detail="Driver is outside this ride's active service area or inside a restricted zone.",
            )

    async def active_driver_ids(self, service_area_id: str, driver_ids: list[str]) -> set[str]:
        if not driver_ids:
            return set()
        rows = (await self.db.execute(
            select(DriverServiceAreaAssignment.driver_id).where(
                DriverServiceAreaAssignment.service_area_id == service_area_id,
                DriverServiceAreaAssignment.is_active.is_(True),
                DriverServiceAreaAssignment.driver_id.in_(driver_ids),
            )
        )).scalars().all()
        return set(rows)
