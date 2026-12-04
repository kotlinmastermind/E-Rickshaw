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
