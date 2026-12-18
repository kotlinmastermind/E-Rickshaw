import json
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


async def _seed_active_service_area(db_session, name, city_code, coordinates):
    zone = GeofenceZone(
        name=name,
        zone_type="SERVICE_AREA",
        city_code=city_code,
        coordinates_json=json.dumps(coordinates),
        is_active=True,
        workflow_status="ACTIVE",
    )
    db_session.add(zone)
    await db_session.flush()
    return zone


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

    stored_city = await db_session.get(MultiCityOperatingConfig, created["id"])
    assert stored_city.tax_rate_percentage == 0.0
    assert stored_city.min_fare_cents == 3000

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
    saved_zone = await _seed_active_service_area(
        db_session,
        "Surat Core Service Area",
        "SURAT",
        surat_poly,
    )
    assert saved_zone.city_code == "SURAT"
    assert saved_zone.is_active is True
    gov.audit(admin.id, "SERVICE_ZONE_SAVED", "geofence_zones", saved_zone.id, {"city_code": "SURAT"})
    await db_session.flush()

    listing = await list_operating_cities(admin, db_session)
    surat = next(city for city in listing["cities"] if city["city_code"] == "SURAT")
    assert surat["active_service_area_count"] == 1
    assert surat["active_fare_rule_count"] == 0
    assert surat["booking_ready"] is False
    assert surat["not_ready_reasons"] == ["No applicable active fare rules for active vehicle categories"]

    # Draft -> Approve -> Activate fare rule workflow (no default fares, no auto-activation)
    active_categories = (await db_session.execute(
        select(VehicleCategory).where(VehicleCategory.is_active.is_(True)).order_by(VehicleCategory.sort_order.asc())
    )).scalars().all()
    assert len(active_categories) >= 2

    first_cat = active_categories[0]
    draft = await gov.create_fare_draft(
        admin.id,
        {
            "category_id": first_cat.id,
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

    # Covered only 1 of multiple active categories -> still NOT READY
    listing_partial = await list_operating_cities(admin, db_session)
    surat_partial = next(city for city in listing_partial["cities"] if city["city_code"] == "SURAT")
    assert surat_partial["active_service_area_count"] == 1
    assert surat_partial["active_fare_rule_count"] == 1
    assert surat_partial["active_vehicle_category_count"] == 1
    assert surat_partial["total_active_vehicle_category_count"] == len(active_categories)
    assert surat_partial["booking_ready"] is False
    assert any("Missing applicable active fare rules" in r for r in surat_partial["not_ready_reasons"])

    # Cover remaining active categories -> READY
    for extra_cat in active_categories[1:]:
        extra_draft = await gov.create_fare_draft(
            admin.id,
            {
                "category_id": extra_cat.id,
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
        await gov.approve_fare_draft(admin.id, extra_draft["id"], f"Approved Surat tariff for {extra_cat.code}")
        await gov.activate_fare_draft(admin.id, extra_draft["id"], effective_from=None)

    listing_ready = await list_operating_cities(admin, db_session)
    surat_ready = next(city for city in listing_ready["cities"] if city["city_code"] == "SURAT")
    assert surat_ready["active_service_area_count"] == 1
    assert surat_ready["active_fare_rule_count"] == len(active_categories)
    assert surat_ready["active_vehicle_category_count"] == len(active_categories)
    assert surat_ready["total_active_vehicle_category_count"] == len(active_categories)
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
async def test_operating_city_readiness_rejects_active_area_without_active_workflow_state(db_session):
    admin = _admin_user()
    city = MultiCityOperatingConfig(
        city_code="LIFECYCLE_CITY",
        city_name="Lifecycle City",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    db_session.add_all([admin, city])
    await db_session.flush()
    db_session.add(GeofenceZone(
        name="Approved but not active lifecycle",
        city_code="LIFECYCLE_CITY",
        zone_type="SERVICE_AREA",
        coordinates_json='[{"lat":25.0,"lng":85.0},{"lat":25.2,"lng":85.0},{"lat":25.2,"lng":85.2},{"lat":25.0,"lng":85.2}]',
        is_active=True,
        workflow_status="APPROVED",
    ))
    await db_session.flush()

    listing = await list_operating_cities(admin, db_session)
    result = next(item for item in listing["cities"] if item["city_code"] == "LIFECYCLE_CITY")
    assert result["active_service_area_count"] == 0
    assert result["invalid_service_area_count"] == 1
    assert result["booking_ready"] is False
    assert any("inconsistent approval lifecycle" in reason for reason in result["not_ready_reasons"])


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
    assert "Active service-area polygon has invalid coordinates or inconsistent approval lifecycle" in rajkot["not_ready_reasons"]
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

    from backend.tests.admin_assets import read_admin_bundle_source
    admin_html = read_admin_bundle_source()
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
        "No sample polygons are preloaded.",
        "onGeoTypeChange",
        "submitCreateFareDraft",
        "approveFareDraft",
        "activateFareDraft",
        "fare-draft-scope",
        "fare-draft-district",
        "fare-draft-cancellation",
        "fare-draft-tax",
        "fare-draft-inter-city",
        "district_code",
        "district_name",
        "/api/v1/admin/fares",
    ):
        assert required_token in admin_html, f"Missing expected Admin SPA wiring: {required_token}"

    assert "KNOWN_GEOFENCE_PRESETS" not in admin_html
    assert "_coordsMatchKnownPreset" not in admin_html
    assert "setGeofencePreset(" not in admin_html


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

    category_list = (await db_session.execute(
        select(VehicleCategory).where(VehicleCategory.is_active.is_(True)).order_by(VehicleCategory.sort_order.asc())
    )).scalars().all()
    assert len(category_list) >= 1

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

            direct_active_geo = await ac.post(
                "/api/v1/admin/geofences",
                json={
                    "name": "Direct Active Bypass",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "VADODARA",
                    "coordinates": vadodara_poly,
                    "surge_multiplier": 1.0,
                    "is_active": True,
                },
            )
            assert direct_active_geo.status_code == 409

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
            service_area_id = geo_res.json()["id"]
            assert geo_res.json()["is_active"] is False
            assert geo_res.json()["workflow_status"] == "DRAFT"

            submit_geo = await ac.post(f"/api/v1/admin/geofences/{service_area_id}/submit")
            assert submit_geo.status_code == 200
            assert submit_geo.json()["workflow_status"] == "IN_REVIEW"
            premature_activation = await ac.post(f"/api/v1/admin/geofences/{service_area_id}/activate")
            assert premature_activation.status_code == 409
            self_approve = await ac.post(
                f"/api/v1/admin/geofences/{service_area_id}/approve",
                json={"reason": "Self approval must be rejected"},
            )
            assert self_approve.status_code == 403

            reviewer = _admin_user()
            db_session.add(reviewer)
            await db_session.commit()
            app.dependency_overrides[get_current_admin] = lambda: reviewer
            approve_geo = await ac.post(
                f"/api/v1/admin/geofences/{service_area_id}/approve",
                json={"reason": "Independent review of the submitted district boundary"},
            )
            assert approve_geo.status_code == 200
            assert approve_geo.json()["workflow_status"] == "APPROVED"
            assert approve_geo.json()["is_active"] is False
            activate_geo = await ac.post(f"/api/v1/admin/geofences/{service_area_id}/activate")
            assert activate_geo.status_code == 200
            assert activate_geo.json()["workflow_status"] == "ACTIVE"
            assert activate_geo.json()["is_active"] is True
            app.dependency_overrides[get_current_admin] = lambda: admin


            for idx, category in enumerate(category_list):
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
                assert any(item["id"] == rule_id for item in drafts_list.json())

                approve_res = await ac.post(
                    f"/api/v1/admin/fares/{rule_id}/approve",
                    json={"reason": f"Approved Vadodara fare tariff {category.code}"},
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

                if idx == 0 and len(category_list) > 1:
                    partial_list = await ac.get("/api/v1/admin/operating-cities")
                    partial_vadodara = next(c for c in partial_list.json()["cities"] if c["city_code"] == "VADODARA")
                    assert partial_vadodara["booking_ready"] is False

            final_list = await ac.get("/api/v1/admin/operating-cities")
            assert final_list.status_code == 200
            vadodara = next(c for c in final_list.json()["cities"] if c["city_code"] == "VADODARA")
            assert vadodara["booking_ready"] is True
            assert vadodara["not_ready_reasons"] == []
            assert vadodara["active_service_area_count"] == 1
            assert vadodara["active_fare_rule_count"] == len(category_list)
            assert vadodara["active_vehicle_category_count"] == len(category_list)
            assert vadodara["total_active_vehicle_category_count"] == len(category_list)
    finally:
        app.dependency_overrides.pop(get_current_admin, None)


@pytest.mark.asyncio
async def test_booking_readiness_requires_all_4_active_categories_covered_1_vs_4(db_session):
    from datetime import datetime, timezone
    from sqlalchemy import select
    from backend.application.services.admin_governance_service import AdminGovernanceService
    from backend.domain.models import VehicleCategory

    admin = _admin_user()
    db_session.add(admin)

    # Ensure exactly 4 globally active vehicle categories
    all_cats = (await db_session.execute(select(VehicleCategory).order_by(VehicleCategory.sort_order.asc()))).scalars().all()
    for idx, cat in enumerate(all_cats):
        cat.is_active = idx < 4
    while len(all_cats) < 4:
        new_cat = VehicleCategory(
            code=f"CAT_{len(all_cats)}_{uuid.uuid4().hex[:4].upper()}",
            name=f"Active Category {len(all_cats) + 1}",
            is_active=True,
        )
        db_session.add(new_cat)
        all_cats.append(new_cat)
    active_four = all_cats[:4]
    await db_session.flush()

    created = await create_operating_city(
        OperatingCityCreate(city_code="GANDHINAGAR", city_name="Gandhinagar", state_code="GJ"),
        admin,
        db_session,
    )
    gov = AdminGovernanceService(db_session)
    await _seed_active_service_area(
        db_session,
        "Gandhinagar Sector Grid",
        "GANDHINAGAR",
        [
            {"lat": 23.18, "lng": 72.60},
            {"lat": 23.26, "lng": 72.60},
            {"lat": 23.26, "lng": 72.70},
            {"lat": 23.18, "lng": 72.70},
        ],
    )

    # 1. Fares for only 1 of 4 active categories -> NOT READY
    d0 = await gov.create_fare_draft(
        admin.id,
        {
            "category_id": active_four[0].id,
            "city_code": "GANDHINAGAR",
            "base_fare_cents": 2000,
            "per_km_cents": 1000,
            "per_minute_cents": 100,
            "minimum_fare_cents": 2000,
            "surge_multiplier": 1.0,
            "effective_from": datetime.now(timezone.utc),
        },
    )
    await gov.approve_fare_draft(admin.id, d0["id"], "Approve Gandhinagar category 1 fare")
    await gov.activate_fare_draft(admin.id, d0["id"], effective_from=None)

    listing_one = await list_operating_cities(admin, db_session)
    gn_one = next(c for c in listing_one["cities"] if c["city_code"] == "GANDHINAGAR")
    assert gn_one["active_vehicle_category_count"] == 1
    assert gn_one["total_active_vehicle_category_count"] == 4
    assert gn_one["booking_ready"] is False
    assert gn_one["not_ready_reasons"] == [
        "Missing applicable active fare rules for 3 of 4 active vehicle categories"
    ]

    # 2. Fares for all 4 active categories -> READY
    for cat in active_four[1:]:
        d = await gov.create_fare_draft(
            admin.id,
            {
                "category_id": cat.id,
                "city_code": "GANDHINAGAR",
                "base_fare_cents": 2500,
                "per_km_cents": 1200,
                "per_minute_cents": 120,
                "minimum_fare_cents": 2500,
                "surge_multiplier": 1.0,
                "effective_from": datetime.now(timezone.utc),
            },
        )
        await gov.approve_fare_draft(admin.id, d["id"], f"Approve Gandhinagar tariff for {cat.code}")
        await gov.activate_fare_draft(admin.id, d["id"], effective_from=None)

    listing_all = await list_operating_cities(admin, db_session)
    gn_all = next(c for c in listing_all["cities"] if c["city_code"] == "GANDHINAGAR")
    assert gn_all["active_vehicle_category_count"] == 4
    assert gn_all["total_active_vehicle_category_count"] == 4
    assert gn_all["booking_ready"] is True
    assert gn_all["not_ready_reasons"] == []


@pytest.mark.asyncio
async def test_booking_readiness_is_not_ready_when_no_active_categories_exist(db_session):
    from sqlalchemy import select
    from backend.application.services.admin_governance_service import AdminGovernanceService
    from backend.domain.models import VehicleCategory

    admin = _admin_user()
    db_session.add(admin)
    cats = (await db_session.execute(select(VehicleCategory))).scalars().all()
    for cat in cats:
        cat.is_active = False
    await db_session.flush()

    await create_operating_city(
        OperatingCityCreate(city_code="JAMNAGAR", city_name="Jamnagar", state_code="GJ"),
        admin,
        db_session,
    )
    gov = AdminGovernanceService(db_session)
    await _seed_active_service_area(
        db_session,
        "Jamnagar Core Zone",
        "JAMNAGAR",
        [
            {"lat": 22.42, "lng": 70.02},
            {"lat": 22.50, "lng": 70.02},
            {"lat": 22.50, "lng": 70.12},
            {"lat": 22.42, "lng": 70.12},
        ],
    )

    listing = await list_operating_cities(admin, db_session)
    jamnagar = next(c for c in listing["cities"] if c["city_code"] == "JAMNAGAR")
    assert jamnagar["active_service_area_count"] == 1
    assert jamnagar["total_active_vehicle_category_count"] == 0
    assert jamnagar["booking_ready"] is False
    assert jamnagar["not_ready_reasons"] == ["No active vehicle categories configured"]


@pytest.mark.asyncio
async def test_geofence_update_and_activation_enforce_registered_active_city_and_polygon_validation(db_session):
    from httpx import ASGITransport, AsyncClient
    from backend.api.deps import get_current_admin
    from backend.main import app

    admin = _admin_user()
    db_session.add(admin)
    await db_session.commit()

    ahmedabad_poly = [
        {"lat": 22.98, "lng": 72.50},
        {"lat": 23.08, "lng": 72.50},
        {"lat": 23.08, "lng": 72.62},
        {"lat": 22.98, "lng": 72.62},
    ]

    app.dependency_overrides[get_current_admin] = lambda: admin
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            city_res = await ac.post(
                "/api/v1/admin/operating-cities",
                json={"city_code": "AHMEDABAD", "city_name": "Ahmedabad", "state_code": "GJ"},
            )
            assert city_res.status_code == 201
            city_id = city_res.json()["id"]

            # Lowercase "service_area" must still be normalized and enforce registered active city
            lowercase_unreg = await ac.post(
                "/api/v1/admin/geofences",
                json={
                    "name": "Unregistered Lowercase Zone",
                    "zone_type": "service_area",
                    "city_code": "NO_CITY_CODE",
                    "coordinates": ahmedabad_poly,
                    "surge_multiplier": 1.0,
                },
            )
            assert lowercase_unreg.status_code == 409

            created_geo = await ac.post(
                "/api/v1/admin/geofences",
                json={
                    "name": "Ahmedabad Operational Zone",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "AHMEDABAD",
                    "coordinates": ahmedabad_poly,
                    "surge_multiplier": 1.0,
                },
            )
            assert created_geo.status_code == 200
            zone_id = created_geo.json()["id"]

            # PUT update with unregistered city -> 409
            bad_city_put = await ac.put(
                f"/api/v1/admin/geofences/{zone_id}",
                json={
                    "name": "Ahmedabad Operational Zone",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "UNREGISTERED_TARGET",
                    "coordinates": ahmedabad_poly,
                    "surge_multiplier": 1.0,
                    "is_active": True,
                },
            )
            assert bad_city_put.status_code == 409

            # PUT update with collinear / invalid polygon -> 422
            bad_poly_put = await ac.put(
                f"/api/v1/admin/geofences/{zone_id}",
                json={
                    "name": "Ahmedabad Operational Zone",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "AHMEDABAD",
                    "coordinates": [
                        {"lat": 23.00, "lng": 72.50},
                        {"lat": 23.02, "lng": 72.52},
                        {"lat": 23.04, "lng": 72.54},
                    ],
                    "surge_multiplier": 1.0,
                    "is_active": False,
                },
            )
            assert bad_poly_put.status_code == 422

            # Deactivate geofence, then deactivate city, then attempt reactivation -> 409
            deact_geo = await ac.delete(f"/api/v1/admin/geofences/{zone_id}")
            assert deact_geo.status_code == 200
            assert deact_geo.json()["is_active"] is False

            deact_city = await ac.patch(
                f"/api/v1/admin/operating-cities/{city_id}",
                json={"is_active": False},
            )
            assert deact_city.status_code == 200
            assert deact_city.json()["catalog_active"] is False

            reactivate_blocked = await ac.put(
                f"/api/v1/admin/geofences/{zone_id}",
                json={
                    "name": "Ahmedabad Operational Zone",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "AHMEDABAD",
                    "coordinates": ahmedabad_poly,
                    "surge_multiplier": 1.0,
                    "is_active": True,
                },
            )
            assert reactivate_blocked.status_code == 409

            # Reactivate city -> direct PUT activation remains blocked; use the approval workflow.
            react_city = await ac.patch(
                f"/api/v1/admin/operating-cities/{city_id}",
                json={"is_active": True},
            )
            assert react_city.status_code == 200

            reactivate_ok = await ac.put(
                f"/api/v1/admin/geofences/{zone_id}",
                json={
                    "name": "Ahmedabad Operational Zone",
                    "zone_type": "SERVICE_AREA",
                    "city_code": "AHMEDABAD",
                    "coordinates": ahmedabad_poly,
                    "surge_multiplier": 1.0,
                    "is_active": True,
                },
            )
            assert reactivate_ok.status_code == 409
    finally:
        app.dependency_overrides.pop(get_current_admin, None)


def _run_alembic_cli(db_url: str, *args: str):
    import os
    import subprocess
    import sys

    env = os.environ.copy()
    env["TESTING"] = "1"
    env["DATABASE_URL_SYNC"] = db_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _sqlite_indexes(engine, table_name: str) -> set[str]:
    from sqlalchemy import text

    with engine.connect() as conn:
        return set(
            conn.execute(
                text("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :tbl"),
                {"tbl": table_name},
            ).scalars()
        )


def _sqlite_columns(engine, table_name: str) -> set[str]:
    from sqlalchemy import inspect

    return {col["name"] for col in inspect(engine).get_columns(table_name)}


def _create_legacy_multi_city_table(
    engine,
    *,
    with_state_code: bool = False,
    with_state_index: bool = False,
    with_unique_city_index: bool = False,
) -> None:
    from sqlalchemy import text

    state_col_sql = ", state_code VARCHAR(8)" if with_state_code else ""
    with engine.begin() as conn:
        conn.execute(text(
            f"""
            CREATE TABLE multi_city_operating_configs (
                id VARCHAR(36) PRIMARY KEY,
                city_code VARCHAR(32),
                city_name VARCHAR(128),
                country VARCHAR(64),
                timezone VARCHAR(64),
                tax_rate_percentage FLOAT,
                min_fare_cents INTEGER,
                is_active BOOLEAN
                {state_col_sql}
            )
            """
        ))
        if with_state_index:
            conn.execute(text(
                "CREATE INDEX ix_multi_city_operating_configs_state_code "
                "ON multi_city_operating_configs (state_code)"
            ))
        if with_unique_city_index:
            conn.execute(text(
                "CREATE UNIQUE INDEX ix_multi_city_operating_configs_city_code_unique "
                "ON multi_city_operating_configs (lower(city_code)) "
                "WHERE city_code IS NOT NULL"
            ))


def test_migration_20261204_01_legacy_table_upgrade_and_state_code_backfill(tmp_path):
    import json
    from sqlalchemy import create_engine, inspect, text

    db_file = tmp_path / "legacy_backfill.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_engine(db_url)
    try:
        _create_legacy_multi_city_table(engine)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO multi_city_operating_configs "
                "(id, city_code, city_name, country, timezone, is_active) VALUES "
                "('1', 'Patna', 'Patna', 'IND', 'Asia/Kolkata', 1), "
                "('2', 'mumbai', 'Mumbai', 'IND', 'Asia/Kolkata', 1), "
                "('3', 'LUCKNOW', 'Lucknow', 'IND', 'Asia/Kolkata', 1), "
                "('4', 'Bengaluru', 'Bengaluru', 'IND', 'Asia/Kolkata', 1), "
                "('5', 'CUSTOM', 'Custom Town', 'IND', 'Asia/Kolkata', 1), "
                "('6', NULL, 'Null City Code', 'IND', 'Asia/Kolkata', 1)"
            ))

        stamp = _run_alembic_cli(db_url, "stamp", "20261202_01")
        assert stamp.returncode == 0, stamp.stderr

        up = _run_alembic_cli(db_url, "upgrade", "20261204_01")
        assert up.returncode == 0, up.stderr

        assert "state_code" in _sqlite_columns(engine, "multi_city_operating_configs")
        indexes = _sqlite_indexes(engine, "multi_city_operating_configs")
        assert "ix_multi_city_operating_configs_state_code" in indexes
        assert "ix_multi_city_operating_configs_city_code_unique" in indexes
        assert "_alembic_migration_ownership" in set(inspect(engine).get_table_names())

        with engine.connect() as conn:
            rows = dict(conn.execute(
                text("SELECT id, state_code FROM multi_city_operating_configs")
            ).all())
            assert rows == {
                "1": "BR",
                "2": "MH",
                "3": "UP",
                "4": "KA",
                "5": None,
                "6": None,
            }
            ownership_raw = conn.execute(
                text("SELECT ownership_json FROM _alembic_migration_ownership WHERE revision = '20261204_01'")
            ).scalar_one()
            assert json.loads(ownership_raw) == {
                "created_ownership_table": True,
                "created_table": False,
                "created_state_code": True,
                "created_state_code_index": True,
                "created_city_code_unique_index": True,
            }
    finally:
        engine.dispose()


def test_migration_20261204_01_downgrade_removes_only_created_objects_and_cleans_metadata(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    db_file = tmp_path / "legacy_downgrade.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_engine(db_url)
    try:
        _create_legacy_multi_city_table(engine)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO multi_city_operating_configs "
                "(id, city_code, city_name, country, timezone, is_active) VALUES "
                "('1', 'PATNA', 'Patna', 'IND', 'Asia/Kolkata', 1)"
            ))

        assert _run_alembic_cli(db_url, "stamp", "20261202_01").returncode == 0
        # Upgrade in process 1
        up = _run_alembic_cli(db_url, "upgrade", "20261204_01")
        assert up.returncode == 0, up.stderr

        # Downgrade in separate process 2
        down = _run_alembic_cli(db_url, "downgrade", "20261202_01")
        assert down.returncode == 0, down.stderr

        cols = _sqlite_columns(engine, "multi_city_operating_configs")
        assert "state_code" not in cols
        assert {"id", "city_code", "city_name", "country", "timezone", "is_active"}.issubset(cols)
        indexes = _sqlite_indexes(engine, "multi_city_operating_configs")
        assert "ix_multi_city_operating_configs_state_code" not in indexes
        assert "ix_multi_city_operating_configs_city_code_unique" not in indexes
        assert "_alembic_migration_ownership" not in set(inspect(engine).get_table_names())

        with engine.connect() as conn:
            city_name = conn.execute(
                text("SELECT city_name FROM multi_city_operating_configs WHERE id = '1'")
            ).scalar_one()
            assert city_name == "Patna"
    finally:
        engine.dispose()


def test_migration_20261204_01_preserves_preexisting_columns_and_indexes_on_downgrade(tmp_path):
    from sqlalchemy import create_engine, inspect
    from backend.domain.models.models import Base

    # 1. Pre-existing schema created by Base.metadata.create_all()
    db_meta = tmp_path / "metadata_created.db"
    db_meta_url = f"sqlite:///{db_meta}"
    meta_engine = create_engine(db_meta_url)
    try:
        Base.metadata.create_all(bind=meta_engine)
        assert _run_alembic_cli(db_meta_url, "stamp", "20261202_01").returncode == 0
        up = _run_alembic_cli(db_meta_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr
        chk = _run_alembic_cli(db_meta_url, "check")
        assert chk.returncode == 0, f"{chk.stdout}\n{chk.stderr}"

        down = _run_alembic_cli(db_meta_url, "downgrade", "20261202_01")
        assert down.returncode == 0, down.stderr
        assert "state_code" in _sqlite_columns(meta_engine, "multi_city_operating_configs")
        indexes = _sqlite_indexes(meta_engine, "multi_city_operating_configs")
        assert "ix_multi_city_operating_configs_state_code" in indexes
        assert "ix_multi_city_operating_configs_city_code_unique" in indexes
        assert "_alembic_migration_ownership" not in set(inspect(meta_engine).get_table_names())
    finally:
        meta_engine.dispose()

    # 2. Mixed legacy schema: state_code + state_code index pre-existed, unique index created by migration
    db_mixed = tmp_path / "mixed_legacy.db"
    db_mixed_url = f"sqlite:///{db_mixed}"
    mixed_engine = create_engine(db_mixed_url)
    try:
        _create_legacy_multi_city_table(
            mixed_engine,
            with_state_code=True,
            with_state_index=True,
            with_unique_city_index=False,
        )
        assert _run_alembic_cli(db_mixed_url, "stamp", "20261202_01").returncode == 0
        assert _run_alembic_cli(db_mixed_url, "upgrade", "20261204_01").returncode == 0
        assert _run_alembic_cli(db_mixed_url, "downgrade", "20261202_01").returncode == 0

        assert "state_code" in _sqlite_columns(mixed_engine, "multi_city_operating_configs")
        mixed_indexes = _sqlite_indexes(mixed_engine, "multi_city_operating_configs")
        assert "ix_multi_city_operating_configs_state_code" in mixed_indexes
        assert "ix_multi_city_operating_configs_city_code_unique" not in mixed_indexes
        assert "_alembic_migration_ownership" not in set(inspect(mixed_engine).get_table_names())
    finally:
        mixed_engine.dispose()


def test_migration_20261204_01_rejects_case_insensitive_duplicate_city_codes(tmp_path):
    import pytest
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import IntegrityError

    # 1. Existing case-insensitive duplicates block upgrade without silent mutation or deletion
    db_dup = tmp_path / "dup_legacy.db"
    db_dup_url = f"sqlite:///{db_dup}"
    dup_engine = create_engine(db_dup_url)
    try:
        _create_legacy_multi_city_table(dup_engine)
        with dup_engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO multi_city_operating_configs "
                "(id, city_code, city_name, country, timezone, is_active) VALUES "
                "('1', 'patna', 'Patna One', 'IND', 'Asia/Kolkata', 1), "
                "('2', 'PATNA', 'Patna Two', 'IND', 'Asia/Kolkata', 1)"
            ))
        assert _run_alembic_cli(db_dup_url, "stamp", "20261202_01").returncode == 0
        up_fail = _run_alembic_cli(db_dup_url, "upgrade", "20261204_01")
        assert up_fail.returncode != 0

        with dup_engine.connect() as conn:
            rows = conn.execute(
                text("SELECT id, city_code FROM multi_city_operating_configs ORDER BY id")
            ).all()
            assert rows == [("1", "patna"), ("2", "PATNA")]
    finally:
        dup_engine.dispose()

    # 2. Upgraded table rejects case-insensitive duplicates while permitting NULL city_code rows
    db_ok = tmp_path / "dup_enforced.db"
    db_ok_url = f"sqlite:///{db_ok}"
    ok_engine = create_engine(db_ok_url)
    try:
        _create_legacy_multi_city_table(ok_engine)
        assert _run_alembic_cli(db_ok_url, "stamp", "20261202_01").returncode == 0
        assert _run_alembic_cli(db_ok_url, "upgrade", "20261204_01").returncode == 0
        with ok_engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO multi_city_operating_configs "
                "(id, city_code, city_name, country, timezone, is_active) VALUES "
                "('1', 'Surat', 'Surat', 'IND', 'Asia/Kolkata', 1), "
                "('2', NULL, 'Unassigned A', 'IND', 'Asia/Kolkata', 1), "
                "('3', NULL, 'Unassigned B', 'IND', 'Asia/Kolkata', 1)"
            ))
        with pytest.raises(IntegrityError):
            with ok_engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO multi_city_operating_configs "
                    "(id, city_code, city_name, country, timezone, is_active) VALUES "
                    "('4', 'surat', 'Surat Duplicate', 'IND', 'Asia/Kolkata', 1)"
                ))
    finally:
        ok_engine.dispose()


def test_migration_20261204_01_upgrade_after_downgrade(tmp_path):
    import json
    from sqlalchemy import create_engine, inspect, text

    db_file = tmp_path / "reupgrade.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_engine(db_url)
    try:
        _create_legacy_multi_city_table(engine)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO multi_city_operating_configs "
                "(id, city_code, city_name, country, timezone, is_active) VALUES "
                "('1', 'PATNA', 'Patna', 'IND', 'Asia/Kolkata', 1)"
            ))

        assert _run_alembic_cli(db_url, "stamp", "20261202_01").returncode == 0
        assert _run_alembic_cli(db_url, "upgrade", "20261204_01").returncode == 0
        assert _run_alembic_cli(db_url, "downgrade", "20261202_01").returncode == 0
        assert "state_code" not in _sqlite_columns(engine, "multi_city_operating_configs")
        assert "_alembic_migration_ownership" not in set(inspect(engine).get_table_names())

        reup = _run_alembic_cli(db_url, "upgrade", "20261204_01")
        assert reup.returncode == 0, reup.stderr
        assert "state_code" in _sqlite_columns(engine, "multi_city_operating_configs")
        indexes = _sqlite_indexes(engine, "multi_city_operating_configs")
        assert "ix_multi_city_operating_configs_state_code" in indexes
        assert "ix_multi_city_operating_configs_city_code_unique" in indexes

        with engine.connect() as conn:
            state_val = conn.execute(
                text("SELECT state_code FROM multi_city_operating_configs WHERE id = '1'")
            ).scalar_one()
            assert state_val == "BR"
            ownership_raw = conn.execute(
                text("SELECT ownership_json FROM _alembic_migration_ownership WHERE revision = '20261204_01'")
            ).scalar_one()
            assert json.loads(ownership_raw) == {
                "created_ownership_table": True,
                "created_table": False,
                "created_state_code": True,
                "created_state_code_index": True,
                "created_city_code_unique_index": True,
            }
    finally:
        engine.dispose()


def test_migration_20261204_01_creates_absent_table_and_blocks_nonempty_downgrade(tmp_path):
    import json
    import pytest
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.exc import IntegrityError

    db_file = tmp_path / "absent_table.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_engine(db_url)
    try:
        assert "multi_city_operating_configs" not in set(inspect(engine).get_table_names())
        assert _run_alembic_cli(db_url, "stamp", "20261202_01").returncode == 0

        up = _run_alembic_cli(db_url, "upgrade", "20261204_01")
        assert up.returncode == 0, up.stderr

        assert "multi_city_operating_configs" in set(inspect(engine).get_table_names())
        cols = {col["name"]: col for col in inspect(engine).get_columns("multi_city_operating_configs")}
        expected_cols = {
            "id", "city_code", "city_name", "state_code", "country",
            "timezone", "tax_rate_percentage", "min_fare_cents", "is_active",
        }
        assert set(cols.keys()) == expected_cols
        assert cols["id"]["primary_key"] == 1
        for nullable_col in expected_cols - {"id"}:
            assert cols[nullable_col]["nullable"] is True

        indexes = _sqlite_indexes(engine, "multi_city_operating_configs")
        assert "ix_multi_city_operating_configs_state_code" in indexes
        assert "ix_multi_city_operating_configs_city_code_unique" in indexes

        with engine.connect() as conn:
            ownership_raw = conn.execute(
                text("SELECT ownership_json FROM _alembic_migration_ownership WHERE revision = '20261204_01'")
            ).scalar_one()
            assert json.loads(ownership_raw) == {
                "created_ownership_table": True,
                "created_table": True,
                "created_state_code": False,
                "created_state_code_index": True,
                "created_city_code_unique_index": True,
            }

        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO multi_city_operating_configs "
                "(id, city_code, city_name, state_code, country, timezone, is_active) VALUES "
                "('1', 'Jaipur', 'Jaipur', 'RJ', 'IND', 'Asia/Kolkata', 1), "
                "('2', NULL, 'Null City', NULL, 'IND', 'Asia/Kolkata', 1)"
            ))
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(text(
                    "INSERT INTO multi_city_operating_configs "
                    "(id, city_code, city_name, state_code, country, timezone, is_active) VALUES "
                    "('3', 'JAIPUR', 'Jaipur Duplicate', 'RJ', 'IND', 'Asia/Kolkata', 1)"
                ))

        # Downgrade must refuse while migration-created table has records and preserve table, indexes, data & ownership
        blocked_down = _run_alembic_cli(db_url, "downgrade", "20261202_01")
        assert blocked_down.returncode != 0
        assert "contains operating-city records" in blocked_down.stderr
        assert "multi_city_operating_configs" in set(inspect(engine).get_table_names())
        assert "_alembic_migration_ownership" in set(inspect(engine).get_table_names())
        preserved_indexes = _sqlite_indexes(engine, "multi_city_operating_configs")
        assert "ix_multi_city_operating_configs_state_code" in preserved_indexes
        assert "ix_multi_city_operating_configs_city_code_unique" in preserved_indexes
        with engine.connect() as conn:
            row_count = conn.execute(text("SELECT COUNT(*) FROM multi_city_operating_configs")).scalar_one()
            assert int(row_count) == 2
            version_num = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert version_num == "20261204_01"

        # Once table is emptied, downgrade removes table, indexes, and migration-created ownership metadata
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM multi_city_operating_configs"))

        down = _run_alembic_cli(db_url, "downgrade", "20261202_01")
        assert down.returncode == 0, down.stderr
        remaining_tables = set(inspect(engine).get_table_names())
        assert "multi_city_operating_configs" not in remaining_tables
        assert "_alembic_migration_ownership" not in remaining_tables

        # Upgrade again after full-table downgrade
        reup = _run_alembic_cli(db_url, "upgrade", "20261204_01")
        assert reup.returncode == 0, reup.stderr
        assert "multi_city_operating_configs" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_migration_20261204_01_preserves_preexisting_and_legacy_ownership_table(tmp_path):
    import json
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    import importlib.util
    from sqlalchemy import create_engine, inspect, text

    # 1. Pre-existing empty _alembic_migration_ownership survives upgrade + downgrade
    db_pre = tmp_path / "preexisting_ownership_table.db"
    db_pre_url = f"sqlite:///{db_pre}"
    pre_engine = create_engine(db_pre_url)
    try:
        with pre_engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE _alembic_migration_ownership "
                "(revision VARCHAR(128) PRIMARY KEY, ownership_json TEXT NOT NULL)"
            ))
        assert _run_alembic_cli(db_pre_url, "stamp", "20261202_01").returncode == 0
        up = _run_alembic_cli(db_pre_url, "upgrade", "20261204_01")
        assert up.returncode == 0, up.stderr
        with pre_engine.connect() as conn:
            ownership_raw = conn.execute(
                text("SELECT ownership_json FROM _alembic_migration_ownership WHERE revision = '20261204_01'")
            ).scalar_one()
            assert json.loads(ownership_raw)["created_ownership_table"] is False

        down = _run_alembic_cli(db_pre_url, "downgrade", "20261202_01")
        assert down.returncode == 0, down.stderr
        assert "multi_city_operating_configs" not in set(inspect(pre_engine).get_table_names())
        assert "_alembic_migration_ownership" in set(inspect(pre_engine).get_table_names())
        with pre_engine.connect() as conn:
            remaining = conn.execute(text("SELECT COUNT(*) FROM _alembic_migration_ownership")).scalar_one()
            assert int(remaining) == 0
    finally:
        pre_engine.dispose()

    # 2. Older ownership record lacking created_ownership_table flag defaults to preserving ownership table
    spec = importlib.util.spec_from_file_location(
        "mig_20261204_01",
        "database/migrations/versions/20261204_01_india_operating_city_directory.py",
    )
    mig = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mig)

    db_old = tmp_path / "older_ownership_record.db"
    old_engine = create_engine(f"sqlite:///{db_old}")
    try:
        _create_legacy_multi_city_table(old_engine, with_state_code=True, with_state_index=True, with_unique_city_index=True)
        with old_engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE _alembic_migration_ownership "
                "(revision VARCHAR(128) PRIMARY KEY, ownership_json TEXT NOT NULL)"
            ))
            conn.execute(text(
                "INSERT INTO _alembic_migration_ownership (revision, ownership_json) VALUES "
                "('20261204_01', '{\"created_table\": false, \"created_state_code\": false, \"created_state_code_index\": false, \"created_city_code_unique_index\": true}')"
            ))
        with old_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.downgrade()

        assert "_alembic_migration_ownership" in set(inspect(old_engine).get_table_names())
        with old_engine.connect() as conn:
            remaining = conn.execute(text("SELECT COUNT(*) FROM _alembic_migration_ownership")).scalar_one()
            assert int(remaining) == 0
    finally:
        old_engine.dispose()


def test_migration_20261204_01_repeated_execution_and_cycles_are_safe(tmp_path):
    import importlib.util
    import json
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect, text

    spec = importlib.util.spec_from_file_location(
        "mig_20261204_01",
        "database/migrations/versions/20261204_01_india_operating_city_directory.py",
    )
    mig = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mig)

    db_file = tmp_path / "repeated_exec.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_engine(db_url)
    try:
        # Repeated upgrade() calls directly when table started absent preserve created_table=True
        for _ in range(2):
            with engine.begin() as conn:
                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    mig.upgrade()

        assert "multi_city_operating_configs" in set(inspect(engine).get_table_names())
        with engine.connect() as conn:
            ownership_raw = conn.execute(
                text("SELECT ownership_json FROM _alembic_migration_ownership WHERE revision = '20261204_01'")
            ).scalar_one()
            assert json.loads(ownership_raw)["created_table"] is True

        # Repeated downgrade() calls directly remove created table on 1st call and no-op safely on 2nd
        for _ in range(2):
            with engine.begin() as conn:
                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    mig.downgrade()

        tables_after_down = set(inspect(engine).get_table_names())
        assert "multi_city_operating_configs" not in tables_after_down
        assert "_alembic_migration_ownership" not in tables_after_down

        # Repeated Alembic CLI upgrade/downgrade cycles on an existing legacy table preserve pre-existing table
        _create_legacy_multi_city_table(engine)
        assert _run_alembic_cli(db_url, "stamp", "20261202_01").returncode == 0
        for _ in range(2):
            assert _run_alembic_cli(db_url, "upgrade", "20261204_01").returncode == 0
            assert "state_code" in _sqlite_columns(engine, "multi_city_operating_configs")
            assert _run_alembic_cli(db_url, "downgrade", "20261202_01").returncode == 0
            assert "multi_city_operating_configs" in set(inspect(engine).get_table_names())
            assert "state_code" not in _sqlite_columns(engine, "multi_city_operating_configs")
            assert "_alembic_migration_ownership" not in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_migration_20261204_01_retains_ownership_record_when_other_revisions_exist(tmp_path):
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect, text

    migration_path = (
        "database/migrations/versions/20261204_01_india_operating_city_directory.py"
    )
    spec = importlib.util.spec_from_file_location("mig_20261204_01_shared_ownership", migration_path)
    migration = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(migration)

    engine = create_engine(f"sqlite:///{tmp_path / 'shared_ownership.db'}")
    try:
        _create_legacy_multi_city_table(
            engine,
            with_state_code=True,
            with_state_index=True,
            with_unique_city_index=True,
        )

        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE _alembic_migration_ownership "
                "(revision VARCHAR(128) PRIMARY KEY, ownership_json TEXT NOT NULL)"
            ))
            conn.execute(text(
                "INSERT INTO _alembic_migration_ownership "
                "(revision, ownership_json) VALUES "
                "('20261204_01', '{\"created_ownership_table\": true, "
                "\"created_table\": false, \"created_state_code\": false, "
                "\"created_state_code_index\": false, "
                "\"created_city_code_unique_index\": false}'), "
                "('other_revision', '{\"created_table\": true}')"
            ))

            context = MigrationContext.configure(conn)
            with Operations.context(context):
                migration.downgrade()

        assert "_alembic_migration_ownership" in set(inspect(engine).get_table_names())

        with engine.connect() as conn:
            revisions = set(conn.execute(text(
                "SELECT revision FROM _alembic_migration_ownership"
            )).scalars())
        assert revisions == {"20261204_01", "other_revision"}
    finally:
        engine.dispose()
