"""Tests for locality-specific tariffs and effective-dated fare activation."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from backend.application.services.admin_governance_service import AdminGovernanceService
from backend.application.services.fare_service import FareService
from backend.domain.models import (
    FareRule,
    GeofenceZone,
    MultiCityOperatingConfig,
    User,
    VehicleCategory,
)


def _id() -> str:
    return str(uuid.uuid4())


def _rule(category_id: str, **scope) -> FareRule:
    now = datetime.now(timezone.utc)
    values = {
        "id": _id(),
        "category_id": category_id,
        "version": 1,
        "base_fare_cents": 1000,
        "per_km_cents": 500,
        "per_minute_cents": 50,
        "minimum_fare_cents": 1000,
        "cancellation_fee_cents": 0,
        "surge_multiplier": 1.0,
        "grace_waiting_minutes": 5,
        "per_minute_waiting_cents": 0,
        "shared_discount_percentage": 0.0,
        "fare_cap_cents": None,
        "tax_percentage": 0.0,
        "amenities_fee_cents": 0,
        "inter_area_surcharge_cents": 0,
        "inter_city_surcharge_cents": 0,
        "inter_state_surcharge_cents": 0,
        "outside_area_surcharge_cents": 0,
        "is_active": True,
        "workflow_status": "ACTIVE",
        "effective_from": now - timedelta(days=1),
    }
    values.update(scope)
    return FareRule(**values)


async def _setup_scope(db_session):
    city_code = "AREA_TEST_" + uuid.uuid4().hex[:6].upper()
    district_code = "DIST_" + uuid.uuid4().hex[:6].upper()
    city = MultiCityOperatingConfig(
        city_code=city_code,
        city_name="Area Tariff Test",
        district_code=district_code,
        district_name="Area Tariff District",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    )
    admin = User(
        id=_id(),
        phone_number="+91" + str(9100000000 + uuid.uuid4().int % 899999999),
        full_name="Area Tariff Admin",
        role="admin",
        is_active=True,
        is_verified=True,
    )
    category = VehicleCategory(
        id=_id(),
        code="AREA_TEST_" + uuid.uuid4().hex[:6].upper(),
        name="Area Tariff Vehicle",
        is_active=True,
        sort_order=1,
    )
    db_session.add_all([city, admin, category])
    await db_session.flush()
    area = GeofenceZone(
        id=_id(),
        name="Area Tariff Draft Boundary",
        zone_type="SERVICE_AREA",
        city_code=city_code,
        state_code="BR",
        coordinates_json=json.dumps([
            {"lat": 25.0, "lng": 85.0},
            {"lat": 25.2, "lng": 85.0},
            {"lat": 25.2, "lng": 85.2},
            {"lat": 25.0, "lng": 85.2},
        ]),
        is_active=False,
        workflow_status="DRAFT",
    )
    db_session.add(area)
    await db_session.flush()
    return admin, category, city, area


@pytest.mark.asyncio
async def test_tariff_resolution_precedence_is_area_then_city_then_district_then_universal(db_session):
    admin, category, city, area = await _setup_scope(db_session)
    district = city.district_code
    area_rule = _rule(category.id, service_area_id=area.id, base_fare_cents=4000)
    city_rule = _rule(category.id, city_code=city.city_code, district_code=district, base_fare_cents=3000)
    district_rule = _rule(category.id, city_code=None, district_code=district, base_fare_cents=2000)
    universal_rule = _rule(category.id, city_code=None, district_code=None, base_fare_cents=1000)
    db_session.add_all([area_rule, city_rule, district_rule, universal_rule])
    await db_session.flush()

    service = FareService(db_session)
    assert (await service.get_active_rule_for_category(
        category.id, city_code=city.city_code, district_code=district, service_area_id=area.id
    )).id == area_rule.id
    assert (await service.get_active_rule_for_category(
        category.id, city_code=city.city_code, district_code=district
    )).id == city_rule.id

    other_city = "OTHER_" + uuid.uuid4().hex[:6].upper()
    db_session.add(MultiCityOperatingConfig(
        city_code=other_city,
        city_name="Other Test Town",
        district_code=district,
        district_name=city.district_name,
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    ))
    await db_session.flush()
    assert (await service.get_active_rule_for_category(
        category.id, city_code=other_city, district_code=district
    )).id == district_rule.id

    no_district_city = "UNRELATED_" + uuid.uuid4().hex[:6].upper()
    db_session.add(MultiCityOperatingConfig(
        city_code=no_district_city,
        city_name="Unrelated Test Town",
        state_code="BR",
        country="IND",
        timezone="Asia/Kolkata",
        is_active=True,
    ))
    await db_session.flush()
    assert (await service.get_active_rule_for_category(
        category.id, city_code=no_district_city
    )).id == universal_rule.id


@pytest.mark.asyncio
async def test_service_area_fare_draft_is_scoped_and_listed_without_activation(db_session):
    admin, category, city, area = await _setup_scope(db_session)
    service = AdminGovernanceService(db_session)
    draft = await service.create_fare_draft(admin.id, {
        "category_id": category.id,
        "service_area_id": area.id,
        "base_fare_cents": 2500,
        "per_km_cents": 900,
        "per_minute_cents": 100,
        "minimum_fare_cents": 2500,
        "surge_multiplier": 1.0,
        "effective_from": datetime.now(timezone.utc),
    })
    assert draft["service_area_id"] == area.id
    assert draft["workflow_status"] == "DRAFT"
    assert draft["is_active"] is False

    rows = await service.list_fare_rules(include_drafts=True, service_area_id=area.id)
    assert len(rows) == 1
    assert rows[0]["service_area_id"] == area.id
    assert rows[0]["service_area_name"] == area.name
    assert rows[0]["effective_status"] == "DRAFT"

    stored = await db_session.get(FareRule, draft["id"])
    assert stored.city_code is None
    assert stored.district_code is None
    assert stored.is_active is False


@pytest.mark.asyncio
async def test_area_fare_draft_rejects_non_service_area_and_conflicting_scope(db_session):
    admin, category, city, area = await _setup_scope(db_session)
    service = AdminGovernanceService(db_session)
    restricted = GeofenceZone(
        id=_id(),
        name="Not a service area",
        zone_type="RESTRICTED",
        city_code=city.city_code,
        coordinates_json=area.coordinates_json,
        is_active=True,
    )
    db_session.add(restricted)
    await db_session.flush()

    values = {
        "category_id": category.id,
        "service_area_id": restricted.id,
        "base_fare_cents": 1000,
        "per_km_cents": 500,
        "per_minute_cents": 50,
        "minimum_fare_cents": 1000,
        "surge_multiplier": 1.0,
        "effective_from": datetime.now(timezone.utc),
    }
    with pytest.raises(HTTPException) as invalid:
        await service.create_fare_draft(admin.id, values)
    assert invalid.value.status_code == 404

    with pytest.raises(HTTPException) as conflicting:
        await service.create_fare_draft(admin.id, {
            **values,
            "service_area_id": area.id,
            "city_code": city.city_code,
        })
    assert conflicting.value.status_code == 422


@pytest.mark.asyncio
async def test_future_fare_activation_preserves_current_rule_and_blocks_second_pending_schedule(db_session):
    admin, category, city, area = await _setup_scope(db_session)
    current = _rule(category.id, city_code=city.city_code, district_code=city.district_code)
    db_session.add(current)
    await db_session.flush()

    service = AdminGovernanceService(db_session)
    draft = await service.create_fare_draft(admin.id, {
        "category_id": category.id,
        "city_code": city.city_code,
        "district_code": city.district_code,
        "base_fare_cents": 3500,
        "per_km_cents": 1100,
        "per_minute_cents": 100,
        "minimum_fare_cents": 3500,
        "surge_multiplier": 1.0,
        "effective_from": datetime.now(timezone.utc),
    })
    await service.approve_fare_draft(admin.id, draft["id"], "Approved future tariff revision")
    activation_at = datetime.now(timezone.utc) + timedelta(hours=2)
    scheduled = await service.activate_fare_draft(admin.id, draft["id"], activation_at)
    assert scheduled["scheduled"] is True
    assert scheduled["effective_status"] == "SCHEDULED"

    await db_session.refresh(current)
    assert current.is_active is True
    current_until = current.effective_until
    if current_until and current_until.tzinfo is None:
        current_until = current_until.replace(tzinfo=timezone.utc)
    assert current_until == activation_at
    resolved = await FareService(db_session).get_active_rule_for_category(
        category.id, city_code=city.city_code, district_code=city.district_code
    )
    assert resolved.id == current.id

    another = await service.create_fare_draft(admin.id, {
        "category_id": category.id,
        "city_code": city.city_code,
        "district_code": city.district_code,
        "base_fare_cents": 4000,
        "per_km_cents": 1200,
        "per_minute_cents": 120,
        "minimum_fare_cents": 4000,
        "surge_multiplier": 1.0,
        "effective_from": datetime.now(timezone.utc),
    })
    await service.approve_fare_draft(admin.id, another["id"], "Approved second future revision")
    replacement_at = activation_at + timedelta(days=1)
    replacement = await service.activate_fare_draft(
        admin.id, another["id"], replacement_at
    )
    assert replacement["scheduled"] is True
    assert replacement["superseded_schedule_ids"] == [draft["id"]]
    scheduled_rule = await db_session.get(FareRule, draft["id"])
    assert scheduled_rule.workflow_status == "APPROVED"
    assert scheduled_rule.is_active is False
    await db_session.refresh(current)
    current_until = current.effective_until
    if current_until and current_until.tzinfo is None:
        current_until = current_until.replace(tzinfo=timezone.utc)
    assert current_until == replacement_at
