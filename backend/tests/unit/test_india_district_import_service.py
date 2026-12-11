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
from backend.application.services import india_district_import_job_service as import_job_service_module
from backend.domain.models import (
    AuditLog,
    FareRule,
    GeofenceZone,
    GeofenceZoneAudit,
    IndiaDistrictImportJob,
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


@pytest.mark.asyncio
async def test_durable_india_district_import_job_persists_payload_and_status(db_session):
    admin = User(
        id=str(uuid.uuid4()), phone_number="+919911223399", full_name="Queued Import Admin",
        role="admin", is_active=True, is_verified=True,
    )
    db_session.add(admin)
    await db_session.flush()
    job = IndiaDistrictImportJob(
        id=str(uuid.uuid4()), submitted_by=admin.id, source_filename="india-districts.geojson.gz",
        payload_gzip=gzip.compress(b"durable-job-test"), status="QUEUED", attempts=0,
    )
    db_session.add(job)
    await db_session.commit()
    persisted = await db_session.get(IndiaDistrictImportJob, job.id)
    assert persisted is not None
    assert persisted.status == "QUEUED"
    assert gzip.decompress(persisted.payload_gzip) == b"durable-job-test"


@pytest.mark.asyncio
async def test_durable_import_worker_claims_queued_job_with_lease(db_session):
    admin = User(
        id=str(uuid.uuid4()), phone_number="+919911223398", full_name="Worker Claim Admin",
        role="admin", is_active=True, is_verified=True,
    )
    job = IndiaDistrictImportJob(
        id=str(uuid.uuid4()), submitted_by=admin.id, source_filename="india-districts.geojson.gz",
        payload_gzip=gzip.compress(b"claim-test"), status="QUEUED", attempts=0,
    )
    db_session.add_all([admin, job])
    await db_session.commit()

    claimed = await import_job_service_module._claim_next_job()
    assert claimed is not None
    assert claimed["id"] == job.id
    assert claimed["admin_id"] == admin.id
    assert gzip.decompress(claimed["payload"]) == b"claim-test"
    persisted = await db_session.get(IndiaDistrictImportJob, job.id)
    await db_session.refresh(persisted)
    assert persisted.status == "PROCESSING"
    assert persisted.attempts == 1
    assert persisted.lease_expires_at is not None


@pytest.mark.asyncio
async def test_admin_import_status_poll_does_not_load_uploaded_payload():
    from datetime import datetime, timezone

    from backend.api.routes.admin import get_india_district_import_status

    class FakeResult:
        def __init__(self, row):
            self.row = row

        def mappings(self):
            return self

        def one_or_none(self):
            return self.row

    class FakeSession:
        def __init__(self):
            now = datetime.now(timezone.utc)
            self.row = {
                "id": "status-poll-test-job",
                "status": "PROCESSING",
                "attempts": 1,
                "source_filename": "india-districts.geojson.gz",
                "created_at": now,
                "started_at": now,
                "completed_at": None,
                "result_json": None,
                "error_message": None,
            }
            self.statement = None

        async def execute(self, statement):
            self.statement = statement
            return FakeResult(self.row)

    db = FakeSession()
    response = await get_india_district_import_status(
        job_id="status-poll-test-job",
        admin=None,
        db=db,
    )

    selected_columns = {column.key for column in db.statement.selected_columns}
    assert "payload_gzip" not in selected_columns
    assert selected_columns == {
        "id",
        "status",
        "attempts",
        "source_filename",
        "created_at",
        "started_at",
        "completed_at",
        "result_json",
        "error_message",
    }
    assert response["job_id"] == "status-poll-test-job"
    assert response["status"] == "PROCESSING"
    assert response["attempts"] == 1
    assert response["result"] is None
    assert response["error"] is None


@pytest.mark.asyncio
async def test_admin_latest_import_status_is_scoped_and_does_not_load_uploaded_payload():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from backend.api.routes.admin import get_latest_india_district_import_status

    class FakeResult:
        def __init__(self, row):
            self.row = row

        def mappings(self):
            return self

        def one_or_none(self):
            return self.row

    class FakeSession:
        def __init__(self, row):
            self.row = row
            self.statement = None

        async def execute(self, statement):
            self.statement = statement
            return FakeResult(self.row)

    now = datetime.now(timezone.utc)
    row = {
        "id": "latest-status-test-job",
        "status": "COMPLETED",
        "attempts": 2,
        "source_filename": "india-districts.geojson.gz",
        "created_at": now,
        "started_at": now,
        "completed_at": now,
        "result_json": '{"districts_imported":779}',
        "error_message": None,
    }
    db = FakeSession(row)
    response = await get_latest_india_district_import_status(
        admin=SimpleNamespace(id="admin-owner-1"),
        db=db,
    )

    selected_columns = {column.key for column in db.statement.selected_columns}
    assert "payload_gzip" not in selected_columns
    assert selected_columns == {
        "id",
        "status",
        "attempts",
        "source_filename",
        "created_at",
        "started_at",
        "completed_at",
        "result_json",
        "error_message",
    }
    assert "submitted_by" in str(db.statement.whereclause)
    assert db.statement._limit_clause.value == 1
    assert response["job"]["job_id"] == "latest-status-test-job"
    assert response["job"]["status"] == "COMPLETED"
    assert response["job"]["result"] == {"districts_imported": 779}
    assert response["job"]["status_url"].endswith("/latest-status-test-job")


@pytest.mark.asyncio
async def test_admin_latest_import_status_returns_empty_when_no_job_exists():
    from types import SimpleNamespace

    from backend.api.routes.admin import get_latest_india_district_import_status

    class FakeResult:
        def mappings(self):
            return self

        def one_or_none(self):
            return None

    class FakeSession:
        async def execute(self, statement):
            self.statement = statement
            return FakeResult()

    response = await get_latest_india_district_import_status(
        admin=SimpleNamespace(id="admin-without-import"),
        db=FakeSession(),
    )
    assert response == {"job": None}


def test_verified_survey_of_india_romanised_display_names_are_applied_by_lgd_code():
    overrides = import_service_module.DISTRICT_DISPLAY_NAME_OVERRIDES

    assert len(overrides) == 60
    assert len(set(overrides)) == 60
    assert import_service_module._canonical_district_display_name("02", "024", "K>NGRA") == "Kangra"
    assert import_service_module._canonical_district_display_name("29", "558", "B\\dar") == "Bidar"
    assert import_service_module._canonical_district_display_name("19", "334", "B|RBH@M") == "Birbhum"

    # Do not apply the source's conflicting ROMANISED values to AP district rows.
    assert import_service_module._canonical_district_display_name("28", "549", "Prakasam") == "Prakasam"
    assert import_service_module._canonical_district_display_name("28", "791", "Polavaram") == "Polavaram"

    # A source-name mismatch is not silently rewritten, even for a mapped LGD code.
    assert import_service_module._canonical_district_display_name("02", "024", "Kangra") == "Kangra"
    assert import_service_module._canonical_district_display_name("02", "024", "Unexpected Name") == "Unexpected Name"


def test_parser_uses_verified_district_display_name_before_creating_operating_records():
    payload = {
        "type": "FeatureCollection",
        "metadata": {"source": "Survey of India District Boundary", "source_dataset_version": "USER_PROVIDED_ARCHIVE_2026-12-09"},
        "features": [{
            "type": "Feature",
            "properties": {
                "state_lgd_code": "02",
                "district_lgd_code": "024",
                "state_name": "HIMACHAL PRADESH",
                "district_name": "K>NGRA",
                "source": "Survey of India District Boundary",
                "source_dataset_version": "USER_PROVIDED_ARCHIVE_2026-12-09",
            },
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[76.0, 30.0], [76.5, 30.0], [76.5, 30.5], [76.0, 30.5], [76.0, 30.0]]],
            },
        }],
    }
    compressed = gzip.compress(json.dumps(payload).encode("utf-8"))
    parsed, _vertices, _source, _version = import_service_module._parse_and_validate_district_geojson(
        io.BytesIO(compressed), minimum_districts=1, minimum_state_count=1
    )
    assert parsed[0]["district_name"] == "Kangra"
