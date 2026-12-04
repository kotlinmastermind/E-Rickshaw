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
    await gov.save_geofence(
        admin.id,
        None,
        {
            "name": "Gandhinagar Sector Grid",
            "zone_type": "SERVICE_AREA",
            "city_code": "GANDHINAGAR",
            "coordinates": [
                {"lat": 23.18, "lng": 72.60},
                {"lat": 23.26, "lng": 72.60},
                {"lat": 23.26, "lng": 72.70},
                {"lat": 23.18, "lng": 72.70},
            ],
            "surge_multiplier": 1.0,
            "is_active": True,
        },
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
    await gov.save_geofence(
        admin.id,
        None,
        {
            "name": "Jamnagar Core Zone",
            "zone_type": "SERVICE_AREA",
            "city_code": "JAMNAGAR",
            "coordinates": [
                {"lat": 22.42, "lng": 70.02},
                {"lat": 22.50, "lng": 70.02},
                {"lat": 22.50, "lng": 70.12},
                {"lat": 22.42, "lng": 70.12},
            ],
            "surge_multiplier": 1.0,
            "is_active": True,
        },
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
                    "is_active": True,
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

            # Reactivate city -> geofence activation via PUT now succeeds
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
            assert reactivate_ok.status_code == 200
            assert reactivate_ok.json()["is_active"] is True
    finally:
        app.dependency_overrides.pop(get_current_admin, None)
