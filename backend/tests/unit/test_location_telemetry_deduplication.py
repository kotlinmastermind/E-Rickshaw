"""Regression tests for bounded GPS-triggered operational event writes."""
import json
from types import SimpleNamespace

import pytest

from backend.application.services import mapbox_modular_services as mapbox_services
from backend.domain.models import GeofenceZone


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _GeofenceResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _Scalars(self._rows)


class _RouteResult:
    def __init__(self, route):
        self._route = route

    def scalar_one_or_none(self):
        return self._route


class _Session:
    def __init__(self, rows=None, route=None):
        self.rows = rows or []
        self.route = route
        self.added = []
        self.commits = 0
        self.refreshes = 0
        self.fail_next_commit = False

    async def execute(self, _statement):
        if self.route is not None:
            return _RouteResult(self.route)
        return _GeofenceResult(self.rows)

    def add(self, value):
        self.added.append(value)

    async def commit(self):
        if self.fail_next_commit:
            self.fail_next_commit = False
            raise RuntimeError("simulated persistence failure")
        self.commits += 1

    async def refresh(self, _value):
        self.refreshes += 1


@pytest.mark.asyncio
async def test_geofence_dwell_events_are_deduplicated_per_driver_zone_and_ride(monkeypatch):
    reservations = set()

    async def reserve(key, value, ex=None, nx=False):
        if nx and key in reservations:
            return False
        reservations.add(key)
        return True

    async def release(key):
        reservations.discard(key)
        return True

    monkeypatch.setattr(mapbox_services.redis_client, "set", reserve)
    monkeypatch.setattr(mapbox_services.redis_client, "delete", release)

    zone = GeofenceZone(
        id="zone-live-cleanup",
        name="Live cleanup test zone",
        zone_type="SERVICE_AREA",
        city_code="TEST_CITY",
        coordinates_json=json.dumps({
            "type": "Polygon",
            "coordinates": [[[85.0, 25.0], [85.2, 25.0], [85.2, 25.2], [85.0, 25.2], [85.0, 25.0]]],
        }),
        is_active=True,
        workflow_status="ACTIVE",
    )
    session = _Session(rows=[zone])

    first = await mapbox_services.GeofenceService.evaluate_geofences(
        session, "driver-live-cleanup", 25.1, 85.1, ride_id="ride-a"
    )
    repeated = await mapbox_services.GeofenceService.evaluate_geofences(
        session, "driver-live-cleanup", 25.1001, 85.1001, ride_id="ride-a"
    )
    next_ride = await mapbox_services.GeofenceService.evaluate_geofences(
        session, "driver-live-cleanup", 25.1, 85.1, ride_id="ride-b"
    )

    assert len(first) == 1
    assert len(repeated) == 1
    assert repeated[0]["zone_id"] == "zone-live-cleanup"
    assert len(next_ride) == 1
    assert len(session.added) == 2
    assert session.commits == 2
    assert all(event.event_type == "DWELL" for event in session.added)


@pytest.mark.asyncio
async def test_route_deviation_alerts_are_deduplicated_and_allow_severity_escalation(monkeypatch):
    reservations = set()

    async def reserve(key, value, ex=None, nx=False):
        if nx and key in reservations:
            return False
        reservations.add(key)
        return True

    async def release(key):
        reservations.discard(key)
        return True

    monkeypatch.setattr(mapbox_services.redis_client, "set", reserve)
    monkeypatch.setattr(mapbox_services.redis_client, "delete", release)

    route = SimpleNamespace(waypoints_json=json.dumps([
        {"latitude": 25.0, "longitude": 85.0},
        {"latitude": 25.01, "longitude": 85.01},
    ]))
    session = _Session(route=route)

    first_warning = await mapbox_services.RouteDeviationService.check_route_deviation(
        session, "ride-deviation", "driver-deviation", 25.003, 85.003
    )
    duplicate_warning = await mapbox_services.RouteDeviationService.check_route_deviation(
        session, "ride-deviation", "driver-deviation", 25.0031, 85.0031
    )
    critical_escalation = await mapbox_services.RouteDeviationService.check_route_deviation(
        session, "ride-deviation", "driver-deviation", 25.02, 85.02
    )

    assert first_warning is not None
    assert first_warning.severity == "WARNING"
    assert duplicate_warning is not None
    assert duplicate_warning.severity == "WARNING"
    assert critical_escalation is not None
    assert critical_escalation.severity == "CRITICAL"
    assert len(session.added) == 2
    assert session.commits == 2
    assert session.refreshes == 0


@pytest.mark.asyncio
async def test_route_distance_scan_short_circuits_when_driver_is_on_route(monkeypatch):
    async def unexpected_set(*_args, **_kwargs):
        raise AssertionError("On-route telemetry must not reserve a deviation alert")

    monkeypatch.setattr(mapbox_services.redis_client, "set", unexpected_set)
    route = SimpleNamespace(waypoints_json=json.dumps([
        {"latitude": 25.0, "longitude": 85.0},
        {"latitude": 25.01, "longitude": 85.01},
    ]))
    session = _Session(route=route)

    result = await mapbox_services.RouteDeviationService.check_route_deviation(
        session, "ride-on-route", "driver-on-route", 25.0001, 85.0001
    )

    assert result is None
    assert session.added == []
    assert session.commits == 0


@pytest.mark.asyncio
async def test_geofence_persistence_failure_releases_cooldown_for_retry(monkeypatch):
    reservations = set()

    async def reserve(key, value, ex=None, nx=False):
        if nx and key in reservations:
            return False
        reservations.add(key)
        return True

    async def release(key):
        reservations.discard(key)
        return True

    monkeypatch.setattr(mapbox_services.redis_client, "set", reserve)
    monkeypatch.setattr(mapbox_services.redis_client, "delete", release)
    zone = GeofenceZone(
        id="zone-retry-cleanup",
        name="Retry cleanup zone",
        zone_type="SERVICE_AREA",
        city_code="TEST_CITY",
        coordinates_json=json.dumps({
            "type": "Polygon",
            "coordinates": [[[85.0, 25.0], [85.2, 25.0], [85.2, 25.2], [85.0, 25.2], [85.0, 25.0]]],
        }),
        is_active=True,
        workflow_status="ACTIVE",
    )
    session = _Session(rows=[zone])
    session.fail_next_commit = True

    with pytest.raises(RuntimeError, match="simulated persistence failure"):
        await mapbox_services.GeofenceService.evaluate_geofences(
            session, "driver-retry-cleanup", 25.1, 85.1, ride_id="ride-retry"
        )

    retry = await mapbox_services.GeofenceService.evaluate_geofences(
        session, "driver-retry-cleanup", 25.1, 85.1, ride_id="ride-retry"
    )

    assert len(retry) == 1
    assert len(session.added) == 2
    assert session.commits == 1
