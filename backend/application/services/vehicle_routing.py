"""
Vehicle-aware routing profile resolution.

The same category resolver is shared by fare calculation, booking persistence,
route previews, and in-trip rerouting so a vehicle cannot silently switch to a
different road-access profile.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from backend.domain.models import VehicleCategory


VEHICLE_CLASSES = frozenset({"car", "two_wheeler", "e_rickshaw"})


def resolve_vehicle_class(vehicle_value: Optional[str]) -> str:
    """Map a category code/name into a supported routing profile without substring collisions."""
    value = (vehicle_value or "").strip().upper().replace("-", "_").replace(" ", "_")
    if not value:
        return "car"

    tokens = {token for token in value.split("_") if token}
    compact = value.replace("_", "")

    # Match explicit three-wheeler forms first. An AUTOMOBILE/SEDAN category
    # must not become an auto-rickshaw merely because it starts with "AUTO".
    is_rickshaw = (
        {"E", "RICKSHAW"}.issubset(tokens)
        or "RICKSHAW" in tokens
        or "TUKTUK" in tokens
        or {"TUK", "TUK"}.issubset(tokens)
        or {"THREE", "WHEELER"}.issubset(tokens)
        or "AUTO" in tokens
        or "3W" in tokens
        or compact in {"3W", "ERICKSHAW", "AUTORICKSHAW", "TUKTUK"}
    )
    if is_rickshaw:
        return "e_rickshaw"

    is_two_wheeler = (
        {"TWO", "WHEELER"}.issubset(tokens)
        or bool(tokens & {"MOTORCYCLE", "MOTORBIKE", "SCOOTER", "MOPED", "BIKE", "2W"})
        or compact in {"2W", "TWOWHEELER", "MOTORCYCLE", "MOTORBIKE", "BICYCLE"}
    )
    if is_two_wheeler:
        return "two_wheeler"

    return "car"


async def resolve_vehicle_class_for_category(
    db: AsyncSession,
    category_id: Optional[str],
) -> str:
    if not category_id:
        return "car"
    category = await db.get(VehicleCategory, category_id)
    if category is None:
        return "car"
    return resolve_vehicle_class(f"{category.code} {category.name}")


def valhalla_costing_for_vehicle(vehicle_class: str) -> str:
    """Use distinct Valhalla profiles for cars, motorcycles, and e-rickshaws."""
    resolved = resolve_vehicle_class(vehicle_class)
    if resolved == "two_wheeler":
        return "motorcycle"
    if resolved == "e_rickshaw":
        # Valhalla has no native e-rickshaw costing model. motor_scooter is the
        # closest powered three-wheeler profile and obeys moped/scooter access tags.
        return "motor_scooter"
    return "auto"


def vehicle_max_speed_kph(vehicle_class: str) -> int:
    resolved = resolve_vehicle_class(vehicle_class)
    if resolved == "e_rickshaw":
        return 35
    if resolved == "two_wheeler":
        return 70
    return 110


def add_route_profile_marker(provider: str, route_label: Optional[str]) -> str:
    """Persist the exact vehicle routing profile alongside route geometry."""
    clean_provider = str(provider or "").strip().upper()
    clean_label = str(route_label or "Verified road route").strip()
    if not clean_provider.startswith("VALHALLA_OSM_"):
        return clean_label[:64]
    marker = f"[{clean_provider}]"
    if clean_label.startswith(marker):
        return clean_label[:64]
    return f"{marker} {clean_label}"[:64]


def route_profile_marker_matches(route_label: Optional[str], expected_provider: str) -> bool:
    marker = f"[{str(expected_provider or '').strip().upper()}]"
    return str(route_label or "").strip().upper().startswith(marker)


def strip_route_profile_marker(route_label: Optional[str]) -> str:
    value = str(route_label or "").strip()
    if value.startswith("[VALHALLA_OSM_"):
        closing = value.find("] ")
        if closing >= 0:
            return value[closing + 2 :].strip()
    return value
