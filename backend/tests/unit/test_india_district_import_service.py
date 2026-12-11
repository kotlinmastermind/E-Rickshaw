import asyncio
import gzip
import io
import json
import threading
import time
import uuid

import pytest
from sqlalchemy import delete, select, text

from backend.application.services.india_district_import_service import IndiaDistrictImportService
from backend.application.services import india_district_import_service as import_service_module
from backend.domain.models import (
    AuditLog,
    FareRule,
    GeofenceZone,
    GeofenceZoneAudit,
    MultiCityOperatingConfig,
    User,
    VehicleCategory,
)


def _geojson(*, overlapping=False):
    first = {
        "type": "Polygon",
        "coordinates": [[
            [85.0, 25.0], [85.5, 25.0], [85.5, 25.5], [85.0, 25.5], [85.0, 25.0]
        ]],
    }
    second_min = 85.4 if overlapping else 85.5
    second = {
        "type": "Polygon",
        "coordinates": [[
            [second_min, 25.0], [86.0, 25.0], [86.0, 25.5], [second_min, 25.5], [second_min, 25.0]
        ]],
    }
    payload = {
        "type": "FeatureCollection",
        "metadata": {"source": "Survey of India District Boundary", "source_dataset_version": "USER_PROVIDED_ARCHIVE_2026-12-09"},
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "state_lgd_code": "10", "district_lgd_code": "220",
                    "state_name": "BIHAR", "district_name": "VAISHALI",
                    "source": "Survey of India District Boundary", "source_dataset_version": "USER_PROVIDED_ARCHIVE_2026-12-09",
                },
                "geometry": first,
            },
            {
                "type": "Feature",
                "properties": {
                    "state_lgd_code": "10", "district_lgd_code": "230",
                    "state_name": "BIHAR", "district_name": "PATNA",
                    "source": "Survey of India District Boundary", "source_dataset_version": "USER_PROVIDED_ARCHIVE_2026-12-09",
                },
                "geometry": second,
            },
        ],
    }
    return gzip.compress(json.dumps(payload, separators=(",", ":")).encode())


@pytest.mark.asyncio
async def test_owner_import_creates_areas_directory_and_uniform_category_tariffs_atomically(db_session):
    # The shared fixture seeds synthetic non-national operational polygons.
    await db_session.execute(delete(GeofenceZone).where(GeofenceZone.zone_type == "SERVICE_AREA"))
    await db_session.flush()
    # Mirror the production PostgreSQL FK, which is intentionally not declared
    # in the legacy ORM mapping. This catches audit-before-zone flush ordering.
    await db_session.execute(text("""
        CREATE TRIGGER enforce_geofence_zone_audit_parent_fk
        BEFORE INSERT ON geofence_zone_audits
        WHEN NEW.zone_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM geofence_zones WHERE id = NEW.zone_id)
        BEGIN
            SELECT RAISE(ABORT, 'geofence_zone_audits.zone_id foreign key violation');
        END
    """))
    admin = User(
        id=str(uuid.uuid4()), phone_number="+919911223344", full_name="Import Admin",
        role="admin", is_active=True, is_verified=True,
    )
    db_session.add(admin)
    await db_session.flush()

    compressed = _geojson()
    service = IndiaDistrictImportService(db_session, minimum_districts=2, minimum_state_count=1)
    result = await service.import_geojson_gzip(io.BytesIO(compressed), admin.id)

    assert result["status"] == "IMPORTED"
    assert result["districts_imported"] == 2
    assert result["service_areas_activated"] == 2
    assert result["boundary_vertices"] == 10
    assert result["default_district_fare_rules_created"] == 2 * len(
        (await db_session.execute(select(VehicleCategory).where(VehicleCategory.is_active.is_(True)))).scalars().all()
    )

    zones = (await db_session.execute(select(GeofenceZone).where(GeofenceZone.zone_type == "SERVICE_AREA"))).scalars().all()
    assert len(zones) == 2
    assert all(zone.is_active and zone.workflow_status == "ACTIVE" for zone in zones)
    assert all(zone.allow_inter_state_trips for zone in zones)
    assert all(zone.max_trip_distance_km == 1000.0 for zone in zones)
    assert all("dataset version USER_PROVIDED_ARCHIVE_2026-12-09" in zone.approval_reason for zone in zones)

    zone_audits = (await db_session.execute(
        select(GeofenceZoneAudit).where(GeofenceZoneAudit.zone_id.in_([zone.id for zone in zones]))
    )).scalars().all()
    assert len(zone_audits) == 2
    assert all(audit.action == "OWNER_IMPORT" for audit in zone_audits)

    tariffs = (await db_session.execute(select(FareRule).where(FareRule.district_code.in_(["LGD_10_220", "LGD_10_230"])))).scalars().all()
    assert len(tariffs) == 2 * len(
        (await db_session.execute(select(VehicleCategory).where(VehicleCategory.is_active.is_(True)))).scalars().all()
    )
    assert set(result["starting_tariffs"]) == {
        category.code for category in (await db_session.execute(
            select(VehicleCategory).where(VehicleCategory.is_active.is_(True))
        )).scalars().all()
    }
    assert len({(rule.category_id, rule.base_fare_cents, rule.per_km_cents, rule.per_minute_cents, rule.minimum_fare_cents) for rule in tariffs}) == len(
        {rule.category_id for rule in tariffs}
    )

    second = await service.import_geojson_gzip(compressed, admin.id)
    assert second["status"] == "ALREADY_IMPORTED"
    assert int((await db_session.execute(select(GeofenceZone.id).where(GeofenceZone.zone_type == "SERVICE_AREA"))).scalars().all().__len__()) == 2


@pytest.mark.asyncio
async def test_owner_import_rejects_overlapping_districts_without_partial_records(db_session):
    await db_session.execute(delete(GeofenceZone).where(GeofenceZone.zone_type == "SERVICE_AREA"))
    admin = User(
        id=str(uuid.uuid4()), phone_number="+919911223345", full_name="Import Admin 2",
        role="admin", is_active=True, is_verified=True,
    )
    db_session.add(admin)
    await db_session.flush()

    service = IndiaDistrictImportService(db_session, minimum_districts=2, minimum_state_count=1)
    with pytest.raises(Exception) as exc:
        await service.import_geojson_gzip(_geojson(overlapping=True), admin.id)
    assert "overlap" in str(exc.value).lower()
    assert int((await db_session.execute(select(GeofenceZone.id).where(GeofenceZone.zone_type == "SERVICE_AREA"))).scalars().all().__len__()) == 0


@pytest.mark.asyncio
async def test_heavy_district_geojson_validation_runs_off_event_loop(monkeypatch):
    loop_thread_id = threading.get_ident()
    worker_thread_ids = []
    worker_started = threading.Event()

    def slow_parser(_stream, _minimum_districts, _minimum_state_count):
        worker_thread_ids.append(threading.get_ident())
        worker_started.set()
        time.sleep(0.2)
        return [], 0, None, None

    monkeypatch.setattr(
        import_service_module,
        "_parse_and_validate_district_geojson",
        slow_parser,
    )

    task = asyncio.create_task(
        import_service_module._parse_and_validate_district_geojson_off_thread(
            io.BytesIO(b""), 2, 1
        )
    )
    # This continuation must run while the simulated CPU-heavy parser is still
    # active; an inline call would block the event loop until the sleep ends.
    await asyncio.sleep(0.02)
    assert worker_started.is_set()
    assert not task.done()
    assert worker_thread_ids and worker_thread_ids[0] != loop_thread_id
    assert await task == ([], 0, None, None)
