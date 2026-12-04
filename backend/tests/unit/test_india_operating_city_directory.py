import uuid

import pytest
from fastapi import HTTPException

from backend.api.routes.admin import (
    OperatingCityCreate,
    OperatingCityUpdate,
    create_operating_city,
    list_operating_cities,
    update_operating_city,
)
from backend.domain.models import GeofenceZone, MultiCityOperatingConfig, User


def _admin_user():
    suffix = uuid.uuid4().hex[:12]
    return User(
        id=str(uuid.uuid4()),
        phone_number=f"+9199{suffix}",
        full_name="Directory Admin",
        role="admin",
        is_active=True,
        is_verified=True,
    )


def test_operating_city_payload_accepts_indian_state_and_normalizes_codes():
    payload = OperatingCityCreate(
        city_code="hajipur",
        city_name=" Hajipur ",
        state_code="br",
    )
    assert payload.city_code == "HAJIPUR"
    assert payload.city_name == "Hajipur"
    assert payload.state_code == "BR"
    assert payload.timezone == "Asia/Kolkata"


def test_operating_city_payload_rejects_non_indian_region():
    with pytest.raises(ValueError, match="28 states or 8 union territories"):
        OperatingCityCreate(
            city_code="TEST_CITY",
            city_name="Test City",
            state_code="XX",
        )


def test_operating_city_payload_rejects_invalid_timezone():
    with pytest.raises(ValueError, match="IANA time-zone"):
        OperatingCityCreate(
            city_code="TEST_CITY",
            city_name="Test City",
            state_code="BR",
            timezone="Not/A_Timezone",
        )


@pytest.mark.asyncio
async def test_city_directory_create_and_list_is_not_booking_activation(db_session):
    admin = _admin_user()
    db_session.add(admin)
    await db_session.flush()

    created = await create_operating_city(
        OperatingCityCreate(city_code="HAJIPUR", city_name="Hajipur", state_code="BR"),
        admin,
        db_session,
    )
    assert created["city_code"] == "HAJIPUR"
    assert created["state_name"] == "Bihar"
    assert created["catalog_active"] is True
    assert created["booking_ready"] is False

    listing = await list_operating_cities(admin, db_session)
    assert listing["country"] == "IND"
    assert len(listing["supported_regions"]) == 36
    hajipur = next(city for city in listing["cities"] if city["city_code"] == "HAJIPUR")
    assert hajipur["booking_ready"] is False
    assert hajipur["active_service_area_count"] == 0
    assert hajipur["active_fare_rule_count"] == 0


@pytest.mark.asyncio
async def test_city_directory_rejects_duplicate_city_code_case_insensitively(db_session):
    admin = _admin_user()
    db_session.add(admin)
    await db_session.flush()
    await create_operating_city(
        OperatingCityCreate(city_code="HAJIPUR", city_name="Hajipur", state_code="BR"),
        admin,
        db_session,
    )
    with pytest.raises(HTTPException) as error:
        await create_operating_city(
            OperatingCityCreate(city_code="hajipur", city_name="Hajipur City", state_code="BR"),
            admin,
            db_session,
        )
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_city_directory_cannot_deactivate_with_active_service_area(db_session):
    admin = _admin_user()
    db_session.add(admin)
    city = MultiCityOperatingConfig(
        city_code="HAJIPUR",
        city_name="Hajipur",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    db_session.add(city)
    await db_session.flush()
    db_session.add(GeofenceZone(
        name="Verified Hajipur operational boundary",
        city_code="HAJIPUR",
        zone_type="SERVICE_AREA",
        coordinates_json='[{"lat":25.68,"lng":85.20},{"lat":25.69,"lng":85.20},{"lat":25.69,"lng":85.21}]',
        is_active=True,
    ))
    await db_session.flush()

    with pytest.raises(HTTPException) as error:
        await update_operating_city(
            city.id,
            OperatingCityUpdate(is_active=False),
            admin,
            db_session,
        )
    assert error.value.status_code == 409
    assert city.is_active is True


@pytest.mark.asyncio
async def test_operating_city_readiness_explicit_reasons_and_lifecycle(db_session):
    from datetime import datetime, timezone
    from pathlib import Path
    from sqlalchemy import select
    from backend.application.services.admin_governance_service import AdminGovernanceService
    from backend.domain.models import AuditLog, FareRule, VehicleCategory

    admin = _admin_user()
    db_session.add(admin)
    await db_session.flush()

    created = await create_operating_city(
        OperatingCityCreate(city_code="SURAT", city_name="Surat", state_code="GJ"),
        admin,
        db_session,
    )
    assert created["booking_ready"] is False
    assert "No active SERVICE_AREA polygon configured" in created["not_ready_reasons"]
    assert "No applicable active fare rules for active vehicle categories" in created["not_ready_reasons"]

    gov = AdminGovernanceService(db_session)
    surat_poly = [
        {"lat": 21.10, "lng": 72.75},
        {"lat": 21.25, "lng": 72.75},
        {"lat": 21.25, "lng": 72.90},
        {"lat": 21.10, "lng": 72.90},
    ]

    # Unregistered city cannot receive an operational SERVICE_AREA polygon
    with pytest.raises(HTTPException) as unreg_exc:
        await gov.save_geofence(
            admin.id,
            None,
            {
                "name": "Unregistered Zone",
                "zone_type": "SERVICE_AREA",
                "city_code": "UNREGISTERED_CITY",
                "coordinates": surat_poly,
                "surge_multiplier": 1.0,
                "is_active": True,
            },
        )
    assert unreg_exc.value.status_code == 409

    # Inactive registered city cannot receive an operational SERVICE_AREA polygon
    deactivated = await update_operating_city(
        created["id"],
        OperatingCityUpdate(is_active=False),
        admin,
        db_session,
    )
    assert deactivated["catalog_active"] is False
    assert "City directory entry is inactive" in deactivated["not_ready_reasons"]
    with pytest.raises(HTTPException) as inactive_exc:
        await gov.save_geofence(
            admin.id,
            None,
            {
                "name": "Surat Inactive Test",
                "zone_type": "SERVICE_AREA",
                "city_code": "SURAT",
                "coordinates": surat_poly,
                "surge_multiplier": 1.0,
                "is_active": True,
            },
        )
    assert inactive_exc.value.status_code == 409

    # Reactivate city and configure SERVICE_AREA polygon
    await update_operating_city(created["id"], OperatingCityUpdate(is_active=True), admin, db_session)
    saved_zone = await gov.save_geofence(
        admin.id,
        None,
        {
            "name": "Surat Core Service Area",
            "zone_type": "SERVICE_AREA",
            "city_code": "SURAT",
            "coordinates": surat_poly,
            "surge_multiplier": 1.0,
            "is_active": True,
        },
    )
    assert saved_zone["city_code"] == "SURAT"
    assert saved_zone["is_active"] is True

    listing = await list_operating_cities(admin, db_session)
    surat = next(city for city in listing["cities"] if city["city_code"] == "SURAT")
    assert surat["active_service_area_count"] == 1
    assert surat["active_fare_rule_count"] == 0
    assert surat["booking_ready"] is False
    assert surat["not_ready_reasons"] == ["No applicable active fare rules for active vehicle categories"]

    # Draft -> Approve -> Activate fare rule workflow (no default fares, no auto-activation)
    category = (await db_session.execute(
        select(VehicleCategory).where(VehicleCategory.is_active.is_(True))
    )).scalars().first()
    assert category is not None

    draft = await gov.create_fare_draft(
        admin.id,
        {
            "category_id": category.id,
            "city_code": "SURAT",
            "base_fare_cents": 2500,
            "per_km_cents": 1100,
            "per_minute_cents": 150,
            "minimum_fare_cents": 2500,
            "surge_multiplier": 1.0,
            "fare_cap_cents": None,
            "effective_from": datetime.now(timezone.utc),
        },
    )
    assert draft["workflow_status"] == "DRAFT"
    assert draft["is_active"] is False

    public_rules = await gov.list_fare_rules(include_drafts=False, city_code="SURAT")
    assert public_rules == []
    with_drafts = await gov.list_fare_rules(include_drafts=True, city_code="SURAT")
    assert len(with_drafts) == 1
    assert with_drafts[0]["workflow_status"] == "DRAFT"

    approved = await gov.approve_fare_draft(admin.id, draft["id"], "Verified Surat city tariff schedule")
    assert approved["workflow_status"] == "APPROVED"
    assert approved["is_active"] is False

    # Still NOT READY before explicit activation
    listing_pre_activate = await list_operating_cities(admin, db_session)
    surat_pre = next(city for city in listing_pre_activate["cities"] if city["city_code"] == "SURAT")
    assert surat_pre["booking_ready"] is False
    assert surat_pre["active_fare_rule_count"] == 0

    activated = await gov.activate_fare_draft(admin.id, draft["id"], effective_from=None)
    assert activated["workflow_status"] == "ACTIVE"
    assert activated["is_active"] is True
    assert activated["city_code"] == "SURAT"

    listing_ready = await list_operating_cities(admin, db_session)
    surat_ready = next(city for city in listing_ready["cities"] if city["city_code"] == "SURAT")
    assert surat_ready["active_service_area_count"] == 1
    assert surat_ready["active_fare_rule_count"] == 1
    assert surat_ready["active_vehicle_category_count"] == 1
    assert surat_ready["booking_ready"] is True
    assert surat_ready["not_ready_reasons"] == []

    # City deactivation protection remains enforced while active fares/service area exist
    with pytest.raises(HTTPException) as deact_exc:
        await update_operating_city(created["id"], OperatingCityUpdate(is_active=False), admin, db_session)
    assert deact_exc.value.status_code == 409

    audit_actions = set(
        (await db_session.execute(select(AuditLog.action).where(AuditLog.actor_id == admin.id))).scalars().all()
    )
    assert {
        "OPERATING_CITY_CREATED",
        "OPERATING_CITY_UPDATED",
        "SERVICE_ZONE_SAVED",
        "FARE_RULE_DRAFT_CREATED",
        "FARE_RULE_APPROVED",
        "FARE_RULE_ACTIVATION_SCHEDULED",
    }.issubset(audit_actions)


@pytest.mark.asyncio
async def test_operating_city_readiness_rejects_invalid_polygon_and_inactive_category_fares(db_session):
    from datetime import datetime, timezone
    from backend.application.services.admin_governance_service import AdminGovernanceService
    from backend.domain.models import FareRule, VehicleCategory

    admin = _admin_user()
    db_session.add(admin)
    city = MultiCityOperatingConfig(
        city_code="RAJKOT",
        city_name="Rajkot",
        state_code="GJ",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    inactive_cat = VehicleCategory(
        id=f"cat_inactive_{uuid.uuid4().hex[:6]}",
        code=f"INACTIVE_{uuid.uuid4().hex[:6].upper()}",
        name="Retired Cart",
        is_active=False,
    )
    db_session.add_all([city, inactive_cat])
    await db_session.flush()

    db_session.add(GeofenceZone(
        name="Corrupt Rajkot Area",
        city_code="RAJKOT",
        zone_type="SERVICE_AREA",
        coordinates_json="not-valid-polygon",
        is_active=True,
    ))
    db_session.add(FareRule(
        category_id=inactive_cat.id,
        city_code="RAJKOT",
        version=1,
        base_fare_cents=2000,
        per_km_cents=1000,
        per_minute_cents=100,
        minimum_fare_cents=2000,
        surge_multiplier=1.0,
        is_active=True,
        workflow_status="ACTIVE",
        effective_from=datetime.now(timezone.utc),
    ))
    await db_session.flush()

    listing = await list_operating_cities(admin, db_session)
    rajkot = next(c for c in listing["cities"] if c["city_code"] == "RAJKOT")
    assert rajkot["active_service_area_count"] == 0
    assert rajkot["invalid_service_area_count"] == 1
    assert rajkot["active_fare_rule_count"] == 0
    assert rajkot["active_vehicle_category_count"] == 0
    assert rajkot["booking_ready"] is False
    assert "Active service-area polygon has invalid coordinates" in rajkot["not_ready_reasons"]
    assert "No applicable active fare rules for active vehicle categories" in rajkot["not_ready_reasons"]

    gov = AdminGovernanceService(db_session)
    with pytest.raises(HTTPException) as collinear_exc:
        await gov.save_geofence(
            admin.id,
            None,
            {
                "name": "Collinear Boundary",
                "zone_type": "SERVICE_AREA",
                "city_code": "RAJKOT",
                "coordinates": [
                    {"lat": 22.25, "lng": 70.75},
                    {"lat": 22.30, "lng": 70.80},
                    {"lat": 22.35, "lng": 70.85},
                ],
                "surge_multiplier": 1.0,
                "is_active": True,
            },
        )
    assert collinear_exc.value.status_code == 422

    with pytest.raises(HTTPException) as cat_exc:
        await gov.create_fare_draft(
            admin.id,
            {
                "category_id": inactive_cat.id,
                "city_code": "RAJKOT",
                "base_fare_cents": 2000,
                "per_km_cents": 1000,
                "per_minute_cents": 100,
                "minimum_fare_cents": 2000,
                "surge_multiplier": 1.0,
                "effective_from": datetime.now(timezone.utc),
            },
        )
    assert cat_exc.value.status_code == 409


def test_admin_spa_connects_india_operating_city_workflows():
    from pathlib import Path

    admin_html = Path("backend/static/admin/index.html").read_text(encoding="utf-8")
    for required_token in (
        "/api/v1/admin/operating-cities",
        "openEditOperatingCityModal",
        "submitEditOperatingCity",
        "manageCityServiceAreas",
        "manageCityTariffs",
        "not_ready_reasons",
        "active_vehicle_category_count",
        "/api/v1/admin/geofences/preview",
        "previewGeofenceBoundary",
        "_coordsMatchKnownPreset",
        "onGeoTypeChange",
        "submitCreateFareDraft",
        "approveFareDraft",
        "activateFareDraft",
        "/api/v1/admin/fares",
    ):
        assert required_token in admin_html, f"Missing expected Admin SPA wiring: {required_token}"


@pytest.mark.asyncio
async def test_operating_city_geofence_and_fare_http_routes_end_to_end(db_session):
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select
    from backend.api.deps import get_current_admin
    from backend.domain.models import VehicleCategory
    from backend.main import app

    admin = _admin_user()
    db_session.add(admin)
    await db_session.commit()

    category = (await db_session.execute(
        select(VehicleCategory).where(VehicleCategory.is_active.is_(True))
    )).scalars().first()
    assert category is not None

    vadodara_poly = [
        {"lat": 22.25, "lng": 73.12},
        {"lat": 22.36, "lng": 73.12},
        {"lat": 22.36, "lng": 73.25},
        {"lat": 22.25, "lng": 73.25},
    ]

    app.dependency_overrides[get_current_admin] = lambda: admin
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            unreg_geo = await ac.post(
                "/api/v1/admin/geofences",
                json={
                    "name": "Missing City Zone",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "NO_SUCH_CITY",
                    "coordinates": vadodara_poly,
                    "surge_multiplier": 1.0,
                },
            )
            assert unreg_geo.status_code == 409

            created_city = await ac.post(
                "/api/v1/admin/operating-cities",
                json={"city_code": "VADODARA", "city_name": "Vadodara", "state_code": "GJ"},
            )
            assert created_city.status_code == 201
            city_id = created_city.json()["id"]
            assert created_city.json()["booking_ready"] is False

            patched_city = await ac.patch(
                f"/api/v1/admin/operating-cities/{city_id}",
                json={"city_name": "Vadodara Metro"},
            )
            assert patched_city.status_code == 200
            assert patched_city.json()["city_name"] == "Vadodara Metro"

            preview_res = await ac.post(
                "/api/v1/admin/geofences/preview",
                json={"coordinates": vadodara_poly},
            )
            assert preview_res.status_code == 200
            assert preview_res.json()["overlap_warnings"] == []

            geo_res = await ac.post(
                "/api/v1/admin/geofences",
                json={
                    "name": "Vadodara Operational Zone",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "VADODARA",
                    "coordinates": vadodara_poly,
                    "surge_multiplier": 1.0,
                },
            )
            assert geo_res.status_code == 200

            draft_res = await ac.post(
                "/api/v1/admin/fares",
                json={
                    "category_id": category.id,
                    "city_code": "VADODARA",
                    "base_fare_cents": 2200,
                    "per_km_cents": 1000,
                    "per_minute_cents": 120,
                    "minimum_fare_cents": 2200,
                    "surge_multiplier": 1.0,
                },
            )
            assert draft_res.status_code == 200
            rule_id = draft_res.json()["id"]
            assert draft_res.json()["workflow_status"] == "DRAFT"

            drafts_list = await ac.get("/api/v1/admin/fares?include_drafts=true&city_code=VADODARA")
            assert drafts_list.status_code == 200
            assert len(drafts_list.json()) == 1
            assert drafts_list.json()[0]["id"] == rule_id

            approve_res = await ac.post(
                f"/api/v1/admin/fares/{rule_id}/approve",
                json={"reason": "Approved Vadodara city fare tariff"},
            )
            assert approve_res.status_code == 200
            assert approve_res.json()["workflow_status"] == "APPROVED"

            activate_res = await ac.post(
                f"/api/v1/admin/fares/{rule_id}/activate",
                json={},
            )
            assert activate_res.status_code == 200
            assert activate_res.json()["workflow_status"] == "ACTIVE"
            assert activate_res.json()["is_active"] is True

            final_list = await ac.get("/api/v1/admin/operating-cities")
            assert final_list.status_code == 200
            vadodara = next(c for c in final_list.json()["cities"] if c["city_code"] == "VADODARA")
            assert vadodara["booking_ready"] is True
            assert vadodara["not_ready_reasons"] == []
            assert vadodara["active_service_area_count"] == 1
            assert vadodara["active_fare_rule_count"] == 1
            assert vadodara["active_vehicle_category_count"] == 1
    finally:
        app.dependency_overrides.pop(get_current_admin, None)
