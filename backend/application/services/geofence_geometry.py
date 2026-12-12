from __future__ import annotations

import json
import math
from typing import Any

import numpy as np
import shapely
from shapely.errors import GEOSException
from shapely.geometry import Point, Polygon, shape, mapping
from shapely.geometry.base import BaseGeometry

MAX_BOUNDARY_VERTICES = 10_000
MAX_STORED_BOUNDARY_VERTICES = 50_000
MIN_PLANAR_AREA = 1e-12
OVERLAP_AREA_EPSILON = 1e-12


def _finite_lon_lat(position: Any) -> list[float]:
    if not isinstance(position, (list, tuple)) or len(position) != 2:
        raise ValueError("GeoJSON positions must contain exactly [longitude, latitude].")
    try:
        lng, lat = float(position[0]), float(position[1])
    except (TypeError, ValueError) as exc:
        raise ValueError("Boundary coordinates must be numeric.") from exc
    if not (math.isfinite(lng) and math.isfinite(lat)):
        raise ValueError("Boundary coordinates must be finite.")
    if not (-180.0 <= lng <= 180.0 and -90.0 <= lat <= 90.0):
        raise ValueError("Boundary coordinate outside valid longitude/latitude range.")
    return [lng, lat]


def _validate_geojson_rings(geometry_type: str, coordinates: Any, max_vertices: int = MAX_BOUNDARY_VERTICES) -> int:
    if geometry_type == "Polygon":
        polygons = [coordinates]
    elif geometry_type == "MultiPolygon":
        polygons = coordinates
    else:
        raise ValueError("Boundary geometry must be a GeoJSON Polygon or MultiPolygon.")

    if not isinstance(polygons, (list, tuple)) or not polygons:
        raise ValueError("Boundary geometry must contain at least one polygon.")

    total_vertices = 0
    for polygon_index, rings in enumerate(polygons):
        if not isinstance(rings, (list, tuple)) or not rings:
            raise ValueError(f"Polygon {polygon_index + 1} must contain an exterior ring.")
        for ring in rings:
            if not isinstance(ring, (list, tuple)) or len(ring) < 4:
                raise ValueError("Every GeoJSON linear ring must contain at least 4 positions including closure.")
            positions = [_finite_lon_lat(position) for position in ring]
            if positions[0] != positions[-1]:
                raise ValueError("Every GeoJSON linear ring must be explicitly closed.")
            if len({(p[0], p[1]) for p in positions[:-1]}) < 3:
                raise ValueError("Every GeoJSON linear ring requires at least 3 distinct vertices.")
            total_vertices += len(positions)
            if total_vertices > max_vertices:
                raise ValueError(
                    f"Boundary exceeds the {max_vertices:,}-vertex limit across exterior and interior rings."
                )
    return total_vertices


def validate_boundary_input(
    raw: Any,
    max_vertices: int = MAX_BOUNDARY_VERTICES,
    *,
    include_normalized: bool = True,
) -> tuple[Any, BaseGeometry]:
    """Validate legacy [{lat,lng}, ...] rings or GeoJSON Polygon/MultiPolygon.

    Legacy lists remain byte-compatible with existing API clients. GeoJSON
    preserves disconnected polygon parts and interior rings without repair.
    """
    if isinstance(raw, list):
        if len(raw) < 3 or len(raw) > max_vertices:
            raise ValueError(f"A service boundary requires 3 to {max_vertices} vertices.")
        points: list[dict[str, float]] = []
        for point in raw:
            if isinstance(point, dict):
                lat_value, lng_value = point.get("lat"), point.get("lng")
            elif isinstance(point, (list, tuple)) and len(point) == 2:
                lng_value, lat_value = point[0], point[1]
            else:
                raise ValueError("Boundary vertex must be {lat,lng} or [longitude,latitude].")
            try:
                lat, lng = float(lat_value), float(lng_value)
            except (TypeError, ValueError) as exc:
                raise ValueError("Boundary coordinates must be numeric.") from exc
            if not (math.isfinite(lat) and math.isfinite(lng)):
                raise ValueError("Boundary coordinates must be finite.")
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
                raise ValueError("Boundary coordinate outside valid latitude/longitude range.")
            points.append({"lat": lat, "lng": lng})
        if len({(p["lat"], p["lng"]) for p in points}) < 3:
            raise ValueError("Boundary requires at least three distinct points.")
        geometry = Polygon([(p["lng"], p["lat"]) for p in points])
        if geometry.is_empty or geometry.area <= MIN_PLANAR_AREA or not geometry.is_valid:
            raise ValueError("Boundary polygon must be valid, non-empty, and non-self-intersecting.")
        return points, geometry

    if not isinstance(raw, dict):
        raise ValueError("Boundary must be a legacy coordinate list or GeoJSON geometry object.")

    geometry_type = raw.get("type")
    coordinates = raw.get("coordinates")
    if geometry_type not in {"Polygon", "MultiPolygon"}:
        raise ValueError("Boundary geometry must be a GeoJSON Polygon or MultiPolygon.")
    _validate_geojson_rings(geometry_type, coordinates, max_vertices=max_vertices)
    try:
        geometry = shape({"type": geometry_type, "coordinates": coordinates})
    except Exception as exc:
        raise ValueError("Boundary GeoJSON geometry could not be parsed.") from exc
    if geometry.is_empty or geometry.area <= MIN_PLANAR_AREA or not geometry.is_valid:
        raise ValueError("Boundary geometry must be valid, non-empty, and non-self-intersecting.")
    if not include_normalized:
        return None, geometry
    normalized = mapping(geometry)
    return {"type": geometry_type, "coordinates": normalized["coordinates"]}, geometry


def _parse_stored_geojson_fast(coordinates_json: str) -> BaseGeometry | None:
    """Parse stored GeoJSON Polygon/MultiPolygon via Shapely's C parser and prepare it.

    Returns None when input should fall back to strict JSON validation (e.g.
    legacy ring arrays or detailed ValueError diagnostics).
    """
    stripped = coordinates_json.lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        geometry = shapely.from_geojson(stripped)
    except (GEOSException, TypeError, ValueError):
        return None
    if geometry is None or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        return None
    if shapely.count_coordinates(geometry) > MAX_STORED_BOUNDARY_VERTICES:
        raise ValueError(
            f"Boundary exceeds the {MAX_STORED_BOUNDARY_VERTICES:,}-vertex limit across exterior and interior rings."
        )
    coords = shapely.get_coordinates(geometry)
    if coords.size == 0 or not np.isfinite(coords).all():
        raise ValueError("Boundary coordinates must be finite.")
    minx, miny, maxx, maxy = geometry.bounds
    if not (-180.0 <= minx <= maxx <= 180.0 and -90.0 <= miny <= maxy <= 90.0):
        raise ValueError("Boundary coordinate outside valid longitude/latitude range.")
    if geometry.is_empty or geometry.area <= MIN_PLANAR_AREA or not geometry.is_valid:
        raise ValueError("Boundary geometry must be valid, non-empty, and non-self-intersecting.")
    shapely.prepare(geometry)
    return geometry


def parse_stored_geometry(coordinates_json: str) -> BaseGeometry:
    if not isinstance(coordinates_json, str):
        raise ValueError("Stored boundary JSON is invalid.")
    fast_geometry = _parse_stored_geojson_fast(coordinates_json)
    if fast_geometry is not None:
        return fast_geometry
    try:
        raw = json.loads(coordinates_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Stored boundary JSON is invalid.") from exc
    _, geometry = validate_boundary_input(
        raw,
        max_vertices=MAX_STORED_BOUNDARY_VERTICES,
        include_normalized=False,
    )
    shapely.prepare(geometry)
    return geometry


def extract_geometry_bbox(coordinates_json: str) -> tuple[float, float, float, float] | None:
    """Return (min_lat, max_lat, min_lng, max_lng) for valid boundary JSON, else None."""
    try:
        geometry = parse_stored_geometry(coordinates_json)
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        return None
    min_lng, min_lat, max_lng, max_lat = geometry.bounds
    return (float(min_lat), float(max_lat), float(min_lng), float(max_lng))


def geometry_to_geojson(geometry: BaseGeometry) -> dict[str, Any]:
    return mapping(geometry)


def point_is_inside(latitude: float, longitude: float, geometry: BaseGeometry) -> bool:
    try:
        lat, lng = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lat) and math.isfinite(lng)):
        return False
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return False
    # covers() includes the external boundary, excludes polygon holes and
    # MultiPolygon gaps, and works for Polygon and MultiPolygon alike.
    return geometry.covers(Point(lng, lat))


def geometries_overlap(left: BaseGeometry, right: BaseGeometry) -> bool:
    if not left.is_valid or not right.is_valid:
        raise ValueError("Cannot compare invalid service-area geometries.")
    return left.intersection(right).area > OVERLAP_AREA_EPSILON
