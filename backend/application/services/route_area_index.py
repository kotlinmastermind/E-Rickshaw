"""Cached district/service-area geometry index and route segmentation.

The index is built from active SERVICE_AREA polygons and reused within one API
worker. It rejects positive-area overlaps, resolves shared-border-only point
matches deterministically, and never silently prices route kilometres outside
configured operational coverage.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import math
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from shapely.geometry import GeometryCollection, LineString, MultiLineString, Point
from shapely.strtree import STRtree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException

from backend.application.services.geofence_geometry import parse_stored_geometry
from backend.domain.models import GeofenceZone, MultiCityOperatingConfig

_CACHE_TTL_SECONDS = 300.0
_REBUILD_FETCH_BATCH_SIZE = 100
_CACHE: Optional["RouteAreaIndex"] = None
_CACHE_LOCK = asyncio.Lock()


def _utc_key(value: Any) -> str:
    if isinstance(value, datetime):
        normalized = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        return normalized.isoformat()
    return value.isoformat() if value is not None and hasattr(value, "isoformat") else str(value or "")


def _haversine_km(a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> float:
    radius = 6371.0088
    lat1, lat2 = math.radians(a_lat), math.radians(b_lat)
    delta_lat = lat2 - lat1
    delta_lng = math.radians(b_lng - a_lng)
    h = math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(h), math.sqrt(max(0.0, 1.0 - h)))


def _line_components(geometry):
    if geometry is None or geometry.is_empty:
        return
    if geometry.geom_type == "LineString":
        if geometry.length > 0:
            yield geometry
    elif geometry.geom_type in {"MultiLineString", "GeometryCollection"}:
        for item in geometry.geoms:
            yield from _line_components(item)


@dataclass(frozen=True)
class OperationalAreaRef:
    """Lightweight ORM-independent service-area metadata retained in cache."""
    id: str
    name: str
    city_code: str
    state_code: str
    is_active: bool
    workflow_status: str
    max_trip_distance_km: float
    allow_cross_area_trips: bool
    allow_inter_city_trips: bool
    allow_inter_state_trips: bool
    outside_destination_policy: str
    max_outside_drop_distance_km: Optional[float]


@dataclass(frozen=True)
class IndexedArea:
    id: str
    name: str
    city_code: str
    state_code: str
    district_code: Optional[str]
    district_name: Optional[str]
    is_active: bool
    workflow_status: str
    geometry: Any
    zone: OperationalAreaRef

    @property
    def sort_key(self) -> tuple[str, str, str]:
        return (self.state_code, self.district_code or self.city_code, self.id)


@dataclass
class RouteAreaIndex:
    cache_key: tuple
    loaded_at: float
    active: list[IndexedArea]
    inactive: list[IndexedArea]
    active_tree: Optional[STRtree]
    inactive_tree: Optional[STRtree]
    active_geometries: list[Any]
    inactive_geometries: list[Any]
    geometries_by_id: dict[str, Any] = field(default_factory=dict)
    updated_at_by_id: dict[str, str] = field(default_factory=dict)

    def cached_geometry_for(self, zone_id: str, updated_at: Any) -> Any:
        expected_key = _utc_key(updated_at)
        if self.updated_at_by_id.get(zone_id) == expected_key:
            return self.geometries_by_id.get(zone_id)
        return None

    @staticmethod
    def _tree_matches(tree: Optional[STRtree], areas: list[IndexedArea], point: Point) -> list[IndexedArea]:
        if tree is None:
            return []
        indices = tree.query(point, predicate="intersects")
        found = [areas[int(i)] for i in indices if areas[int(i)].geometry.covers(point)]
        # A point strictly inside two polygons is a real overlap. A point only
        # on a shared border is assigned deterministically by official district
        # order so boundary coordinates do not create random booking failures.
        interiors = [area for area in found if area.geometry.contains(point)]
        if len(interiors) > 1:
            raise HTTPException(503, "Overlapping operational service areas were detected at this location; booking is blocked until GIS topology is reconciled.")
        if len(interiors) == 1:
            return interiors
        return sorted(found, key=lambda area: area.sort_key)[:1]

    def active_matches(self, latitude: float, longitude: float) -> list[IndexedArea]:
        return self._tree_matches(self.active_tree, self.active, Point(float(longitude), float(latitude)))

    def inactive_matches(self, latitude: float, longitude: float) -> list[IndexedArea]:
        return self._tree_matches(self.inactive_tree, self.inactive, Point(float(longitude), float(latitude)))

    def split_route(self, points: list[dict[str, Any]], route_distance_km: float, duration_minutes: float) -> list[dict[str, Any]]:
        if not isinstance(points, list) or len(points) < 2:
            raise HTTPException(503, "The maps provider did not return route geometry. Cross-district fare calculation requires a road-route polyline.")
        if len(points) > 50000:
            raise HTTPException(422, "Route geometry contains too many vertices for fare segmentation.")

        coordinates: list[tuple[float, float]] = []
        for point in points:
            try:
                lat = float(point.get("latitude", point.get("lat")))
                lng = float(point.get("longitude", point.get("lng", point.get("lon"))))
            except (AttributeError, TypeError, ValueError):
                raise HTTPException(422, "Maps route geometry contains an invalid coordinate.")
            if not (math.isfinite(lat) and math.isfinite(lng) and -90 <= lat <= 90 and -180 <= lng <= 180):
                raise HTTPException(422, "Maps route geometry contains a coordinate outside WGS84 bounds.")
            if not coordinates or coordinates[-1] != (lng, lat):
                coordinates.append((lng, lat))
        if len(coordinates) < 2:
            raise HTTPException(503, "The maps provider returned an unusable route geometry.")

        accumulated: dict[str, dict[str, Any]] = {}
        first_seen = 0
        uncovered_km = 0.0
        geometry_distance_km = 0.0

        for start, end in zip(coordinates, coordinates[1:]):
            leg = LineString([start, end])
            if leg.length <= 0:
                continue
            leg_km = _haversine_km(start[1], start[0], end[1], end[0])
            if leg_km <= 0:
                continue
            geometry_distance_km += leg_km
            if self.active_tree is None:
                uncovered_km += leg_km
                continue

            candidate_indices = self.active_tree.query(leg, predicate="intersects")
            intervals: list[tuple[float, float, IndexedArea]] = []
            cut_positions = [0.0, leg.length]
            for raw_index in candidate_indices:
                area = self.active[int(raw_index)]
                intersection = leg.intersection(area.geometry)
                for part in _line_components(intersection):
                    coords = list(part.coords)
                    if len(coords) < 2:
                        continue
                    pos_a = leg.project(Point(coords[0]))
                    pos_b = leg.project(Point(coords[-1]))
                    lo, hi = sorted((pos_a, pos_b))
                    if hi - lo <= leg.length * 1e-10:
                        continue
                    intervals.append((lo, hi, area))
                    cut_positions.extend((lo, hi))

            cuts = sorted(set(max(0.0, min(leg.length, v)) for v in cut_positions))
            for lo, hi in zip(cuts, cuts[1:]):
                if hi - lo <= leg.length * 1e-10:
                    continue
                midpoint = (lo + hi) / 2.0
                matches = [area for a, b, area in intervals if a - 1e-10 <= midpoint <= b + 1e-10]
                segment_km = leg_km * ((hi - lo) / leg.length)
                if not matches:
                    uncovered_km += segment_km
                    continue
                # District boundaries are topologically disjoint. If a GPS route
                # lies exactly on a shared boundary, choose the canonical LGD sort
                # order rather than double-charging that small segment.
                area = sorted(matches, key=lambda value: value.sort_key)[0]
                entry = accumulated.get(area.id)
                if entry is None:
                    entry = {
                        "service_area_id": area.id,
                        "service_area_name": area.name,
                        "city_code": area.city_code,
                        "state_code": area.state_code,
                        "district_code": area.district_code,
                        "district_name": area.district_name,
                        "distance_km": 0.0,
                        "first_seen": first_seen,
                    }
                    accumulated[area.id] = entry
                    first_seen += 1
                entry["distance_km"] += segment_km

        if geometry_distance_km <= 0 or route_distance_km <= 0:
            raise HTTPException(503, "The maps route has no measurable distance; fare calculation is unavailable.")
        tolerance_km = max(0.05, float(route_distance_km) * 0.005)
        if uncovered_km > tolerance_km:
            raise HTTPException(
                409,
                f"The road route leaves configured district booking coverage for {uncovered_km:.2f} km. Fare calculation is blocked until that area is configured.",
            )
        assigned_km = sum(item["distance_km"] for item in accumulated.values())
        if not accumulated or assigned_km <= 0:
            raise HTTPException(409, "No active district booking area covers the road route.")

        # Scale polyline geodesic proportions to the maps provider's authoritative
        # road distance. This compensates for encoded-polyline rounding while
        # retaining the district-by-district route proportions.
        scale = float(route_distance_km) / assigned_km
        result = sorted(accumulated.values(), key=lambda item: item["first_seen"])
        for item in result:
            item["distance_km"] = round(item["distance_km"] * scale, 6)
        # Preserve the exact route distance after rounding on the last segment.
        if result:
            result[-1]["distance_km"] = round(
                float(route_distance_km) - sum(item["distance_km"] for item in result[:-1]), 6
            )
        total_distance = sum(item["distance_km"] for item in result)
        for item in result:
            item["duration_minutes"] = round(float(duration_minutes) * item["distance_km"] / total_distance, 4)
        if result:
            result[-1]["duration_minutes"] = round(
                float(duration_minutes) - sum(item["duration_minutes"] for item in result[:-1]), 4
            )
        for item in result:
            item.pop("first_seen", None)
        return result


def _build_route_area_index_sync(
    cache_key: tuple,
    loaded_at: float,
    zone_rows: list[Any],
    directory: dict[str, tuple[Any, Any]],
) -> RouteAreaIndex:
    """Parse stored boundaries, construct STRtrees, and verify polygon topology off the event loop."""
    active: list[IndexedArea] = []
    inactive: list[IndexedArea] = []
    geometries_by_id: dict[str, Any] = {}
    updated_at_by_id: dict[str, str] = {}

    for zone in zone_rows:
        if not zone.city_code or not zone.city_code.strip():
            if zone.is_active:
                raise HTTPException(503, f"Active service area '{zone.name}' has no city/district mapping.")
            continue
        status = str(getattr(zone, "workflow_status", "") or "").strip().upper()
        if zone.is_active and status != "ACTIVE":
            raise HTTPException(503, f"Active service area '{zone.name}' has inconsistent approval state.")
        try:
            geometry = parse_stored_geometry(zone.coordinates_json)
        except (TypeError, ValueError, KeyError) as exc:
            if zone.is_active:
                raise HTTPException(503, f"Active service area '{zone.name}' has invalid district geometry.") from exc
            continue
        district_code, district_name = directory.get(zone.city_code.strip().upper(), (None, None))
        area_ref = OperationalAreaRef(
            id=zone.id,
            name=zone.name,
            city_code=zone.city_code.strip().upper(),
            state_code=(zone.state_code or "").strip().upper(),
            is_active=bool(zone.is_active),
            workflow_status=status,
            max_trip_distance_km=float(getattr(zone, "max_trip_distance_km", 50.0) or 50.0),
            allow_cross_area_trips=bool(getattr(zone, "allow_cross_area_trips", True)),
            allow_inter_city_trips=bool(getattr(zone, "allow_inter_city_trips", True)),
            allow_inter_state_trips=bool(getattr(zone, "allow_inter_state_trips", False)),
            outside_destination_policy=str(getattr(zone, "outside_destination_policy", "DENY") or "DENY"),
            max_outside_drop_distance_km=getattr(zone, "max_outside_drop_distance_km", None),
        )
        area = IndexedArea(
            id=zone.id, name=zone.name, city_code=zone.city_code.strip().upper(),
            state_code=(zone.state_code or "").strip().upper(),
            district_code=str(district_code).strip().upper() if district_code else None,
            district_name=district_name,
            is_active=bool(zone.is_active), workflow_status=status, geometry=geometry, zone=area_ref,
        )
        geometries_by_id[zone.id] = geometry
        updated_at_by_id[zone.id] = _utc_key(getattr(zone, "updated_at", None))
        (active if zone.is_active else inactive).append(area)

    active_geometries = [area.geometry for area in active]
    inactive_geometries = [area.geometry for area in inactive]
    active_tree = STRtree(active_geometries) if active else None
    inactive_tree = STRtree(inactive_geometries) if inactive else None
    if active_tree is not None:
        for i, area in enumerate(active):
            for raw_j in active_tree.query(area.geometry, predicate="intersects"):
                j = int(raw_j)
                if j <= i:
                    continue
                other = active[j]
                # Prepared touches() means boundaries meet without interior overlap (intersection area == 0).
                if area.geometry.touches(other.geometry):
                    continue
                if area.geometry.intersection(other.geometry).area > 1e-12:
                    raise HTTPException(
                        503,
                        f"Active service areas '{area.name}' and '{other.name}' overlap; booking is blocked until GIS topology is reconciled.",
                    )

    return RouteAreaIndex(
        cache_key=cache_key,
        loaded_at=loaded_at,
        active=active,
        inactive=inactive,
        active_tree=active_tree,
        inactive_tree=inactive_tree,
        active_geometries=active_geometries,
        inactive_geometries=inactive_geometries,
        geometries_by_id=geometries_by_id,
        updated_at_by_id=updated_at_by_id,
    )


async def get_route_area_index(db: AsyncSession) -> RouteAreaIndex:
    """Build/reuse the spatial index without re-reading polygon JSON on cache hits.

    Every request reads only the small zone and district-directory metadata
    needed to detect a change. The large coordinates_json column is fetched
    only when the process cache is cold, expired, or the metadata has changed.
    """
    global _CACHE
    metadata_rows = (await db.execute(
        select(
            GeofenceZone.id,
            GeofenceZone.name,
            GeofenceZone.city_code,
            GeofenceZone.state_code,
            GeofenceZone.is_active,
            GeofenceZone.workflow_status,
            GeofenceZone.updated_at,
        )
        .where(GeofenceZone.zone_type == "SERVICE_AREA")
        .order_by(GeofenceZone.id)
    )).all()
    directory_rows = (await db.execute(select(
        MultiCityOperatingConfig.city_code,
        MultiCityOperatingConfig.district_code,
        MultiCityOperatingConfig.district_name,
    ))).all()
    cache_key = (
        tuple(
            (
                row.id,
                row.name,
                row.city_code or "",
                row.state_code or "",
                bool(row.is_active),
                str(row.workflow_status or ""),
                _utc_key(row.updated_at),
            )
            for row in metadata_rows
        ),
        tuple(sorted(
            (
                str(row.city_code).strip().upper(),
                str(row.district_code or "").strip().upper(),
                str(row.district_name or "").strip(),
            )
            for row in directory_rows if row.city_code
        )),
    )
    now = time.monotonic()
    if _CACHE is not None and _CACHE.cache_key == cache_key and now - _CACHE.loaded_at < _CACHE_TTL_SECONDS:
        return _CACHE

    async with _CACHE_LOCK:
        now = time.monotonic()
        if _CACHE is not None and _CACHE.cache_key == cache_key and now - _CACHE.loaded_at < _CACHE_TTL_SECONDS:
            return _CACHE

        # Fetch coordinates_json in keyset batches so cross-region queries stay well within statement timeouts.
        raw_zones: list[Any] = []
        last_id: Optional[str] = None
        while True:
            stmt = (
                select(
                    GeofenceZone.id,
                    GeofenceZone.name,
                    GeofenceZone.city_code,
                    GeofenceZone.state_code,
                    GeofenceZone.is_active,
                    GeofenceZone.workflow_status,
                    GeofenceZone.updated_at,
                    GeofenceZone.max_trip_distance_km,
                    GeofenceZone.allow_cross_area_trips,
                    GeofenceZone.allow_inter_city_trips,
                    GeofenceZone.allow_inter_state_trips,
                    GeofenceZone.outside_destination_policy,
                    GeofenceZone.max_outside_drop_distance_km,
                    GeofenceZone.coordinates_json,
                )
                .where(GeofenceZone.zone_type == "SERVICE_AREA")
                .order_by(GeofenceZone.id)
                .limit(_REBUILD_FETCH_BATCH_SIZE)
            )
            if last_id is not None:
                stmt = stmt.where(GeofenceZone.id > last_id)
            batch = (await db.execute(stmt)).all()
            if not batch:
                break
            raw_zones.extend(batch)
            last_id = batch[-1].id
            if len(batch) < _REBUILD_FETCH_BATCH_SIZE:
                break

        directory = {
            str(row.city_code).strip().upper(): (row.district_code, row.district_name)
            for row in directory_rows if row.city_code
        }
        _CACHE = await asyncio.to_thread(
            _build_route_area_index_sync,
            cache_key,
            now,
            raw_zones,
            directory,
        )
        return _CACHE


def get_cached_route_area_index() -> Optional[RouteAreaIndex]:
    """Return the current in-process index snapshot without triggering a DB query."""
    return _CACHE


def invalidate_route_area_index_cache() -> None:
    global _CACHE
    _CACHE = None
